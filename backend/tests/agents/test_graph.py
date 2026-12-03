"""전체 그래프: 2번 → 3·4번 인계와 그래프 구성 (LLM 호출 없음).

이름·번호·금액은 모두 테스트를 위해 지어낸 값이다. 실제 데이터 세트와 관계없다.
"""

from datetime import date
from types import SimpleNamespace

from atech_review.contract_review_schema import Adjustment, BundleReview, ContractReviewResult, Finding, Quote, Step
from atech_review.graph.handoff import route, source_span
from atech_review.graph.pipeline import build_graph, review_queue
from atech_review.matching_schema import ContractBundle, DocumentRef, MatchBasis, MatchingResult, TxnMatch
from atech_review.schema import SourceRef, Transaction
from changhoon_review.models import ReviewPackage

CLOSING = date(2026, 12, 31)
PAGE = "제5조 판매장려금\n연간 구매금액이 1,000원을   초과하면 전체 구매금액의 3%를 지급한다."


def txn(i, amount, ledger="AR", code="C1"):
    return Transaction(txn_id=i, ledger=ledger, date=date(2026, 6, 1), counterparty_code=code,
                       counterparty_name="거래처A", amount=amount, source=SourceRef(file="l.xlsx", sheet="s", row=6))


QUOTE = Quote(file_name="c.pdf", page=1, text="1,000원을 초과하면 전체 구매금액의 3%를 지급")


def unit(review_id, findings, txns, needs_human=None):
    return BundleReview(review_id=review_id, counterparty_names=["거래처A"], txn_ids=[t.txn_id for t in txns],
                        findings=findings, needs_human=needs_human)


def finding(status, txn_ids, **kw):
    return Finding(assertion=kw.pop("assertion", "completeness"), status=status, txn_ids=txn_ids, summary="s", **kw)


def page_text(f, p):
    return PAGE if (f, p) == ("c.pdf", 1) else None


def test_source_span_keeps_the_original_text():
    assert source_span("1,000원을 초과하면", PAGE) == "1,000원을   초과하면"
    assert source_span("없는 문장입니다", PAGE) is None


def test_route_sends_issues_to_agents_and_the_rest_to_save_or_human():
    txns = [txn("T1", 600), txn("T2", 700), txn("T3", 50), txn("T4", 80), txn("T5", 90)]
    issue = finding("issue", ["T1", "T2"], evidence=[QUOTE])
    review = ContractReviewResult(reviews=[
        unit("계약 K-1", [issue], txns[:2]),
        unit("계약 K-2", [finding("ok", ["T3"])], [txns[2]]),
        unit("계약 K-3", [finding("insufficient", ["T4"], missing_item="계약서")], [txns[3]]),
        unit("계약 K-4", [], [txns[4]], needs_human="문서 읽기 실패"),
    ])
    out = route(txns, review, CLOSING, page_text, "run-1")
    assert [c["review_id"] for c in out.closed] == ["계약 K-2"]
    assert [(h["review_id"], h["reason"]) for h in out.human] == [("계약 K-3", "자료요청: 계약서"),
                                                                  ("계약 K-4", "문서 읽기 실패")]
    package = ReviewPackage.model_validate(out.packages[0].model_dump(mode="json"))
    assert package.case.txn_ids == ["T1", "T2"] and package.evidence_review.status == "Sufficient"
    assert [r.quote for r in package.evidence_review.references] == ["1,000원을   초과하면 전체 구매금액의 3%를 지급"]


def test_route_passes_recomputable_steps_and_sends_disagreements_to_review():
    txns = [txn("T1", 600), txn("T2", 700)]
    issue = finding("issue", ["T1", "T2"], evidence=[QUOTE])
    unsure = finding("issue", ["T1"], assertion="valuation", evidence=[QUOTE])
    units = [unit("계약 K-1", [issue], txns), unit("계약 K-2", [unsure], txns[:1])]
    done = Adjustment(calc_id="계약 K-1:A1", review_id="계약 K-1", assertion="completeness",
                      txn_ids=["T1", "T2"], status="done", amount=39, formula="1,300 × 0.03", steps=[
                          Step(name="거래 합계", operation="sum_transactions", result=1_300, txn_ids=["T1", "T2"]),
                          Step(name="곱", operation="multiply", inputs={"factors": ["1300", "0.03"]}, result=39,
                               final=True)])
    review_ = Adjustment(calc_id="계약 K-2:A1", review_id="계약 K-2", assertion="valuation", txn_ids=["T1"],
                         status="review", formula="검증 엇갈림: 원장 확인 조건에 맞는 거래가 있음")
    review = ContractReviewResult(reviews=units, adjustments=[done, review_])
    out = route(txns, review, CLOSING, page_text, "run-1")
    assert [(h["review_id"], h["state"]) for h in out.human] == [("계약 K-2", "review")]
    assert "코드 검증과 엇갈림" in out.human[0]["reason"]
    package = ReviewPackage.model_validate(out.packages[0].model_dump(mode="json"))
    first, last = package.calculation.results
    assert first.source_transaction_ids == ["T1", "T2"] and (last.operation, last.result) == ("multiply", 39)
    assert "수정 금액" in last.explanation


def test_amount_without_recomputable_steps_is_passed_as_skipped():
    txns = [txn("T1", 600)]
    review = ContractReviewResult(
        reviews=[unit("계약 K-1", [finding("issue", ["T1"], evidence=[QUOTE])], txns)],
        adjustments=[Adjustment(calc_id="계약 K-1:A1", review_id="계약 K-1", assertion="completeness",
                                txn_ids=["T1"], status="done", amount=500, formula="원문 금액 500")])
    [calc] = route(txns, review, CLOSING, page_text).packages[0].calculation.results
    assert (calc.status, calc.result) == ("Skipped", 500)


def test_case_is_split_by_ledger_and_counterparty():
    txns = [txn("T1", 1), txn("T2", 2, ledger="AP", code="C2")]
    review = ContractReviewResult(reviews=[unit("계약 K-1", [finding("issue", ["T1", "T2"])],
                                                txns)])
    out = route(txns, review, CLOSING, page_text)
    assert [(p.case.case_id, p.case.txn_ids) for p in out.packages] == [("CR001-1AR", ["T1"]), ("CR001-2AP", ["T2"])]


def test_graph_has_the_architecture_nodes():
    nodes = set(build_graph().get_graph().nodes)
    assert {"normalize", "match", "review", "handoff", "opinion", "hitl", "save"} <= nodes


def test_every_state_type_is_registered_for_checkpoints():
    """State에 새 타입을 넣고 등록을 잊으면 사람 검토 뒤 재개가 막힌다."""
    from typing import get_args, get_type_hints

    from atech_review.graph.pipeline import STATE_TYPES, State

    def ours(tp):
        yield from (x for a in get_args(tp) for x in ours(a))
        if isinstance(tp, type) and tp.__module__.startswith("atech_review"):
            yield tp

    used = {t for hint in get_type_hints(State, include_extras=True).values() for t in ours(hint)}
    assert used and used <= set(STATE_TYPES)


def test_review_queue_collects_every_node():
    contract = DocumentRef(file_name="c.pdf", role="contract", document_no="K-9")
    empty = ContractBundle(contract_no="K-9", contract_documents=[contract])
    missing = TxnMatch(txn_id="T9", ledger="AR", status="missing")
    matching = MatchingResult(bundles=[empty], data_requests=[missing],
                              unlinked_documents=[DocumentRef(file_name="lost.pdf", role="evidence")],
                              total_transactions=1)
    state = {
        "intake": SimpleNamespace(issues=["대사 불일치"]),
        "matching": matching,
        "matching_report": SimpleNamespace(unresolved=[{"file_name": "e.pdf", "reason": "없음"}]),
        "human": [{"review_id": "계약 K-3", "reason": "자료요청: 계약서"}],
        "agent_results": [{"case_id": "CR001", "processing_state": "Rework", "error": "검수 실패"},
                          {"case_id": "CR002", "processing_state": "Completed"}],
        "opinion": True,
    }
    ids = [q["id"] for q in review_queue(state)]
    assert ids == ["0번-1", "1번-미해결-1", "1번-문서-lost.pdf", "1번-자료요청", "1번-빈계약-K-9", "계약 K-3", "CR001"]


def test_unresolved_line_folds_into_contract_already_sent_to_accountant():
    """1번 미해결 문서 행의 계약을 2번이 이미 Case나 사람 검토로 넘겼으면 따로 띄우지 않는다.
    2번이 넘기지 않은 계약이면 그대로 띄운다 (2번이 놓쳤을 때 대비)."""
    contract = DocumentRef(file_name="c.pdf", role="contract", document_no="K-1")
    bill = DocumentRef(file_name="bill.pdf", role="evidence")
    other_contract = DocumentRef(file_name="d.pdf", role="contract")
    covered = ContractBundle(contract_no="K-1", contract_documents=[contract], evidence_documents=[bill],
                             transactions=[txn("T1", 100)],
                             matches=[TxnMatch(txn_id="T1", ledger="AR", status="linked", documents=[contract, bill],
                                              basis=[MatchBasis(method="contract_no", detail="K-1")])])
    other = ContractBundle(contract_no="K-2", contract_documents=[other_contract], transactions=[txn("T2", 100)],
                           matches=[TxnMatch(txn_id="T2", ledger="AR", status="linked", documents=[other_contract, bill],
                                            basis=[MatchBasis(method="contract_no", detail="K-2")])])
    unresolved = [{"file_name": "bill.pdf", "reason": "원장에 해당 거래 없음"},
                  {"file_name": "x.pdf", "reason": "원장에 해당 거래 없음", "line": {"contract_no": "K-1"}},
                  {"file_name": "y.pdf", "reason": "원장에 해당 거래 없음", "line": {"contract_no": "K-2"}}]
    base = {"intake": SimpleNamespace(issues=[]),
            "matching": MatchingResult(bundles=[covered, other], total_transactions=2),
            "matching_report": SimpleNamespace(unresolved=unresolved), "opinion": True}
    case = {"packages": [{"case": {"case_id": "CR001", "txn_ids": ["T1"]}}]}
    assert [q["id"] for q in review_queue({**base, **case})] == ["1번-미해결-3"]
    human = {"human": [{"review_id": "계약 K-1", "txn_ids": ["T1"], "reason": "자료요청"}]}
    assert [q["id"] for q in review_queue({**base, **human})] == ["1번-미해결-3", "계약 K-1"]
    assert [q["id"] for q in review_queue(base)] == ["1번-미해결-1", "1번-미해결-2", "1번-미해결-3"]


def test_same_txn_in_two_contracts_goes_to_human_only_when_judgments_differ():
    t = [txn("T1", 1)]
    same = ContractReviewResult(reviews=[unit("계약 K-1", [finding("ok", ["T1"])], t),
                                         unit("계약 K-2", [finding("ok", ["T1"])], t)])
    assert same.conflicts == []
    differ = ContractReviewResult(reviews=[unit("계약 K-1", [finding("ok", ["T1"])], t),
                                           unit("계약 K-2", [finding("issue", ["T1"])], t)])
    assert [(c["txn_id"], set(c["statuses"])) for c in differ.conflicts] == [("T1", {"계약 K-1", "계약 K-2"})]


# ── 의견 생성 서브에이전트 (3번 → RAG → 4번) ──────────────────────────
def _case_package():
    txns = [txn("T1", 600), txn("T2", 700)]
    review = ContractReviewResult(reviews=[unit("계약 K-1", [finding("issue", ["T1", "T2"], evidence=[QUOTE])], txns)])
    return route(txns, review, CLOSING, page_text, "run-1").packages[0].model_dump(mode="json")


class _Response:  # AgentReviewResponse 대신 (3·4번 모델의 필수 칸을 테스트에서 채우지 않으려고)
    def __init__(self, **kw):
        self.kw = kw

    def model_dump(self, mode=None):
        return {"case_id": self.kw["case_id"], "processing_state": self.kw["processing_state"]}


def _run_opinion(monkeypatch, verdicts, status="Review", max_revisions=None, fail=None, evidence=None, feedback=(),
                 seen=None):
    import changhoon_review.crew as crew
    import changhoon_review.models as models
    from atech_review.graph import opinion

    calls = {"write": 0, "check": 0, "feedback": []}
    seen = seen if seen is not None else {}

    def write(package, revision=None, references=None):
        calls["write"] += 1
        calls["feedback"].append(revision and revision["control"].disposition)
        seen.setdefault("revisions", []).append(revision)
        seen.setdefault("write_references", []).append(references)
        if fail == "write":
            raise RuntimeError("x")
        return SimpleNamespace(status=status)

    def check(package, draft, references=None):
        calls["check"] += 1
        seen.setdefault("references", []).append(references)
        n = calls["check"] - 1
        return SimpleNamespace(disposition=verdicts[n], rework_requests=[],
                               standards_feedback=list(feedback[n]) if n < len(feedback) else [])

    monkeypatch.setattr(crew, "run_accounting_review", write)
    monkeypatch.setattr(crew, "run_control_review", check)
    monkeypatch.setattr(models, "AgentReviewResponse", _Response)
    if max_revisions is not None:
        monkeypatch.setattr(opinion, "MAX_REVISIONS", max_revisions)
    package = _case_package()
    if evidence:
        package["evidence_review"].update(status=evidence, missing_items=["검수확인서"])
    out = opinion.build_opinion_graph().invoke({"package": package, "agent_results": []})
    return out["agent_results"][0], calls


def test_opinion_subgraph_passes_or_goes_to_human(monkeypatch):
    result, calls = _run_opinion(monkeypatch, ["Pass"])
    assert result["processing_state"] == "WaitingHuman" and (calls["write"], calls["check"]) == (1, 1)
    result, _ = _run_opinion(monkeypatch, ["Pass"], status="Closed")
    assert result["processing_state"] == "Completed"
    result, calls = _run_opinion(monkeypatch, ["Rework"], evidence="Insufficient")  # 자료 부족: 다시 써도 같은 보류 초안
    assert result["processing_state"] == "Rework" and (calls["write"], calls["check"]) == (1, 1)


def test_opinion_subgraph_revision_loop_and_failure(monkeypatch):
    result, calls = _run_opinion(monkeypatch, ["Rework", "Pass"])  # 기본 상한 1: 4번 지적을 받아 한 번 다시 씀
    assert result["processing_state"] == "WaitingHuman" and result["revisions"] == 1
    assert calls["feedback"] == [None, "Rework"]
    result, calls = _run_opinion(monkeypatch, ["Rework", "Rework"])  # 다시 써도 미통과면 사람에게
    assert result["processing_state"] == "Rework" and result["revisions"] == 1 and calls["write"] == 2
    result, calls = _run_opinion(monkeypatch, ["Pass"], fail="write")
    assert result["processing_state"] == "Failed" and calls["check"] == 0


def test_opinion_subgraph_default_revision_cap_is_one(monkeypatch):
    from atech_review.graph import opinion

    assert opinion.MAX_REVISIONS == 1
    result, calls = _run_opinion(monkeypatch, ["Rework", "Rework"], max_revisions=opinion.MAX_REVISIONS)
    assert result["processing_state"] == "Rework" and result["revisions"] == 1
    assert (calls["write"], calls["check"]) == (2, 2)


def test_opinion_subgraph_searches_first_and_rewrites_only_on_rework(monkeypatch):
    """검색이 3번보다 먼저다. 3번은 첫 작성부터 검색 결과를 받고, 기준 피드백만으로는 다시 쓰지 않는다."""
    from atech_review.graph import rag

    refs = [{"type": "clause", "기준서": "1115", "문단범위": "B83~B86", "판정": "직접"}]
    monkeypatch.setattr(rag, "retrieve", lambda package, draft=None: refs)
    seen = {}
    result, calls = _run_opinion(monkeypatch, ["Pass"], max_revisions=1,
                                 feedback=[["K-IFRS 제1115호 문단 B83: 통제 이전 요건을 대응"]], seen=seen)
    assert (calls["write"], calls["check"]) == (1, 1) and result["revisions"] == 0  # 기준 피드백은 회계사 참고
    assert seen["write_references"] == [refs] and seen["references"] == [refs] and result["references"] == refs
    # 4번 수정 요청이면 1회 다시 쓰고, 다시 쓸 때도 같은 검색 결과와 직전 초안·4번 결과를 받는다
    seen = {}
    result, calls = _run_opinion(monkeypatch, ["Rework", "Pass"], max_revisions=1, seen=seen)
    assert (calls["write"], calls["check"]) == (2, 2) and result["revisions"] == 1
    assert seen["revisions"][0] is None and seen["revisions"][1]["draft"] is not None
    assert seen["write_references"] == [refs, refs]


def test_opinion_subgraph_does_not_rewrite_pending(monkeypatch):
    result, calls = _run_opinion(monkeypatch, ["Rework"], status="Pending", max_revisions=1)
    assert (calls["write"], calls["check"]) == (1, 1) and result["processing_state"] == "Rework"


def test_opinion_subgraph_keeps_the_round_before_rewrite_and_its_reasons(monkeypatch):
    """다시 쓴 Case는 직전 회차의 4번 결과와 다시 쓴 이유(수정 요청/기준 피드백)를 결과에 남긴다."""
    from atech_review.graph import opinion

    result, _ = _run_opinion(monkeypatch, ["Rework", "Pass"], max_revisions=1)
    (round1,) = result["revision_history"]
    assert round1["reasons"] == ["수정 요청"] and round1["control_review"].disposition == "Rework"
    result, _ = _run_opinion(monkeypatch, ["Rework", "Pass"], max_revisions=1, feedback=[["K-IFRS 제1116호 문단 18: …"]])
    assert result["revision_history"][0]["reasons"] == ["수정 요청", "기준 피드백"]
    result, _ = _run_opinion(monkeypatch, ["Pass"], max_revisions=1)
    assert result["revision_history"] == []
    assert opinion.rewrite_reasons(SimpleNamespace(disposition="Rework", standards_feedback=["x"])) == ["수정 요청", "기준 피드백"]
