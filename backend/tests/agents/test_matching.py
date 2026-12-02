"""1번 매칭: 에이전트 해석의 원문 대조, Code 연결, 에이전트 판단 검증, 결과 조립. 실제 LLM은 호출하지 않는다."""

from datetime import date
from pathlib import Path

import pytest

from atech_review.config import PROJECT_ROOT, load_yaml
from atech_review.matching.assemble import assemble
from atech_review.matching.documents import find_txn_ids, has_date, has_number, verify_facts
from atech_review.matching.link import Ambiguous, Link, _match_line, link_by_code
from atech_review.matching.resolve import check_choice, resolve_by_search, search_ledger, search_result, verifiable
from atech_review.matching_schema import DocumentFacts, DocumentLine
from atech_review.schema import SourceRef, Transaction
from conftest import cached_intake

CFG = load_yaml("matching.yaml")

# ── 테스트용 가상 값 ───────────────────────────────────────────────────
# 아래 이름·번호·금액은 모두 테스트를 위해 지어낸 값이다. 실제 데이터 세트의 거래처·전표와 관계없고,
# 매칭 코드(backend/src)는 어떤 거래처·번호도 직접 쓰지 않는다. 값을 바꿔도 테스트의 뜻은 같아야 한다.
PARTY_A = "거래처A"          # 기본 거래처
PARTY_B = "거래처B"          # 월별 반복 거래가 있는 거래처 (기간 합계 검증용)
PARTY_C = "거래처C"          # 파일명에만 이름이 있는 거래처 (파일명 대조 검증용)
UNKNOWN_PARTY = "없는거래처"  # 원문에 없는 이름 (환각 제거 검증용)
# 계약번호 K-1, K-2 ... / 전표번호 T1, T2 ... / 파일명 c.pdf(계약서) e.pdf(증빙) p.pdf(정책) 도 같은 가상 값이다.


def txn(txn_id, amount, d, party=PARTY_A, contract_no="K-1", ledger="AR"):
    return Transaction(txn_id=txn_id, ledger=ledger, date=d, counterparty_code="C1", counterparty_name=party,
                       amount=amount, contract_no=contract_no, source=SourceRef(file="l.xlsx", sheet="s", row=6))


def doc(name, kind="evidence", **kw):
    return DocumentFacts(file_name=name, kind=kind, **kw)


# ── 원문 대조 ─────────────────────────────────────────────────────────
def test_value_checks_are_format_independent():
    # 형식이 서로 다른 값(쉼표 금액, 점 구분 날짜, 단위 붙은 수량)을 섞은 가상 본문
    text = "공급가액 18,000,000원 / 완료일 2026.12.15 / 수량 4,000 EA"
    assert has_number(text, 18_000_000) and has_number(text, 4000)
    assert not has_number(text, 1_800_000)  # 부분 일치는 인정하지 않는다
    assert has_date(text, date(2026, 12, 15)) and not has_date(text, date(2026, 12, 16))
    assert has_date("2026년 1월 4일자로", date(2026, 1, 4))
    assert find_txn_ids("T-0001 과 T-00011", ["T-0001", "T-0002"]) == ["T-0001"]


def test_verify_facts_drops_values_not_in_source():
    raw = {"kind": "evidence", "title": "작업완료보고", "document_no": "WO-1", "issued_date": "2026-12-15",
           "counterparties": [PARTY_C, UNKNOWN_PARTY], "contract_nos": ["K-7", "K-999"],
           "lines": [{"counterparty": None, "description": "보수", "amount": 18000000, "quantity": None,
                      "date": "2026-12-15", "period_from": "2026-01-01", "period_to": "2026-11-30"},
                     {"counterparty": None, "description": "환각", "amount": 99, "quantity": None,
                      "date": None, "period_from": None, "period_to": None}]}
    text = "문서번호: WO-1 작성일: 2026-12-15 관련 계약 K-7 공급가액 18,000,000원"
    f = verify_facts(raw, text, f"{PARTY_C}_작업완료보고_1.pdf", [])
    assert f.contract_nos == ["K-7"] and f.counterparties == [PARTY_C]  # 거래처는 파일명에서도 확인
    assert len(f.lines) == 1 and f.lines[0].amount == 18_000_000
    assert f.lines[0].period_from is None  # 에이전트가 추론한 기간은 원문에 없으면 버린다
    assert any("K-999" in w for w in f.warnings) and any("99" in w for w in f.warnings)


# ── Code 연결 ─────────────────────────────────────────────────────────
def test_txn_id_document_links_only_listed_ids():
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 200, date(2026, 2, 5))]
    facts = {"m.pdf": doc("m.pdf", txn_ids=["T1"], contract_nos=["K-1"])}
    out = link_by_code(txns, facts)
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "txn_id")]


def test_document_with_failed_interpretation_still_links_by_txn_id():
    txns = [txn("T1", 100, date(2026, 1, 5))]
    failed = doc("m.pdf", kind="other", agent_error="문서 해석 실패 (InternalServerError)", txn_ids=["T1"])
    unreadable = doc("x.pdf", kind="other", read_error="PDF 열기 실패", txn_ids=["T1"])
    out = link_by_code(txns, {"m.pdf": failed, "x.pdf": unreadable})
    assert [(lk.txn_id, lk.file_name) for lk in out.links] == [("T1", "m.pdf")]


def test_interpret_documents_retries_only_failed_documents(tmp_path, monkeypatch):
    from atech_review.matching import documents as docs_mod

    monkeypatch.setattr(docs_mod.time, "sleep", lambda _: None)
    calls = []

    def fake_interpret(pdf, txn_ids, cfg, ask, cache_dir, party_names=()):
        calls.append(pdf.name)
        failed = pdf.name == "b.pdf" and calls.count("b.pdf") == 1
        return doc(pdf.name, agent_error="과부하" if failed else None), "", 0.0

    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"%PDF")
    monkeypatch.setattr(docs_mod, "interpret_document", fake_interpret)
    facts, _, _ = docs_mod.interpret_documents(tmp_path, [], ask=None, cache_dir=None)
    assert sorted(calls) == ["a.pdf", "b.pdf", "b.pdf"] and facts["b.pdf"].agent_error is None


def test_txn_id_document_also_links_lines_without_ids():
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 70, date(2026, 2, 5), party=PARTY_B, contract_no=None)]
    line = DocumentLine(counterparty=PARTY_B, amount=70)
    out = link_by_code(txns, {"s.pdf": doc("s.pdf", kind="summary", txn_ids=["T1"], lines=[line])})
    assert sorted((lk.txn_id, lk.method) for lk in out.links) == [("T1", "txn_id"), ("T2", "counterparty_amount_date")]


def test_lines_already_explained_by_txn_ids_are_not_relinked():
    """전표번호 줄을 에이전트가 lines에도 넣었더라도, 다른 달의 같은 금액 거래에 잘못 잇지 않는다."""
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 100, date(2026, 2, 5))]
    monthly = doc("m.pdf", txn_ids=["T1"], lines=[DocumentLine(counterparty=PARTY_A, amount=100)])
    out = link_by_code(txns, {"m.pdf": monthly})
    assert [lk.txn_id for lk in out.links] == ["T1"] and not out.ambiguous


def test_contract_document_number_counts_as_contract_no():
    txns = [txn("T1", 100, date(2026, 1, 5))]
    out = link_by_code(txns, {"c.pdf": doc("c.pdf", kind="contract", document_no="K-1")})
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "contract_no")]


def test_contract_document_links_every_txn_of_contract():
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 200, date(2026, 2, 5)), txn("T3", 300, date(2026, 3, 5),
                                                                                  contract_no="K-2")]
    out = link_by_code(txns, {"c.pdf": doc("c.pdf", kind="contract", contract_nos=["K-1"])})
    assert sorted(lk.txn_id for lk in out.links) == ["T1", "T2"]


def test_same_amount_lines_are_split_by_date_or_left_ambiguous():
    txns = [txn("T1", 18_000_000, date(2026, 12, 1)), txn("T2", 18_000_000, date(2026, 12, 15))]
    dated = doc("w1.pdf", contract_nos=["K-1"], lines=[DocumentLine(amount=18_000_000, date=date(2026, 12, 15))])
    undated = doc("w2.pdf", contract_nos=["K-1"], lines=[DocumentLine(amount=18_000_000)])
    out = link_by_code(txns, {"w1.pdf": dated, "w2.pdf": undated})
    assert [(lk.txn_id, lk.file_name) for lk in out.links] == [("T2", "w1.pdf")]
    assert [a.file_name for a in out.ambiguous] == ["w2.pdf"]


def test_contract_document_with_non_transaction_amounts_links_whole_contract():
    """계약번호가 적힌 문서의 금액이 원가·재고처럼 어느 거래금액과도 다르면 계약 단위로 잇는다."""
    txns = [txn("T1", 180, date(2026, 12, 22))]
    inventory = doc("i.pdf", contract_nos=["K-1"], lines=[DocumentLine(amount=108)])
    out = link_by_code(txns, {"i.pdf": inventory})
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "contract_no")] and not out.ambiguous


def test_line_without_amount_links_by_unique_date():
    txns = [txn("T1", 100, date(2026, 12, 27), contract_no=None), txn("T2", 100, date(2026, 11, 2), contract_no=None)]
    bl = doc("b.pdf", counterparties=[PARTY_A], lines=[DocumentLine(date=date(2026, 12, 27))])
    out = link_by_code(txns, {"b.pdf": bl})
    assert [lk.txn_id for lk in out.links] == ["T1"] and not out.ambiguous


def test_unmatched_zero_transaction_is_not_a_missing_amount():
    """거래로 분류된 0원을 버리거나 미상으로 취급하지 않는다. 기장 상태는 별도 분류한다."""
    txns = [txn("T1", 100, date(2026, 1, 20), contract_no=None), txn("T2", 100, date(2026, 2, 20), contract_no=None)]
    note = DocumentLine(counterparty=PARTY_A, amount=0, description="장려금 미반영")
    blank = DocumentLine(amount=0, description="거래처 없는 기록 없음 확인")
    out = link_by_code(txns, {"s.pdf": doc("s.pdf", kind="summary", lines=[note, blank])})
    assert not out.links and len(out.ambiguous) == 2  # 0원 거래도 후보가 없으면 확인 대상으로 보존
    assert not verifiable(out.ambiguous[0].line, txns[:1], txns)
    by_id = {t.txn_id: t for t in txns}
    assert "합계" in check_choice(out.ambiguous[0], ["T1", "T2"], {"T1", "T2"}, by_id)  # 0과 미상을 구분한다


def test_summary_period_sum_and_zero_lines():
    txns = [txn(f"T{m}", 10, date(2026, m, 28), party=PARTY_B, contract_no=None) for m in range(1, 13)]
    line = DocumentLine(counterparty=PARTY_B, amount=110, period_from=date(2026, 1, 1), period_to=date(2026, 11, 30))
    zero = DocumentLine(counterparty=PARTY_B, amount=0)
    out = link_by_code(txns, {"s.pdf": doc("s.pdf", kind="summary", lines=[line, zero])})
    assert sorted(lk.txn_id for lk in out.links) == sorted(f"T{m}" for m in range(1, 12))
    assert {lk.method for lk in out.links} == {"period_sum"}
    assert [a.line.amount for a in out.ambiguous] == [0]  # 금액 0인 줄은 금액으로 잇지 않고 에이전트 판단으로


def test_counterparty_only_document_is_not_verifiable():
    txns = [txn("T1", 100, date(2026, 1, 5), contract_no=None), txn("T2", 200, date(2026, 2, 5), contract_no=None)]
    out = link_by_code(txns, {f"{PARTY_A}_검수확인서.pdf": doc(f"{PARTY_A}_검수확인서.pdf", counterparties=[PARTY_A])})
    assert not out.links and len(out.ambiguous) == 1 and out.ambiguous[0].line is None


# ── 이름 찾기 · 수량·날짜 범위 · 계약 기간 · 연결 안 된 문서 보고 ──────────
def test_ledger_names_found_by_code_become_candidates():
    """에이전트가 자사 이름만 뽑아도, Code가 원문·파일명에서 찾은 원장 거래처로 후보를 잡는다."""
    from atech_review.matching.documents import find_ledger_parties

    assert find_ledger_parties("수신: 우리회사", f"{PARTY_A}_확인서.pdf", [PARTY_A, PARTY_B]) == [PARTY_A]
    txns = [txn("T1", 100, date(2026, 12, 29), contract_no=None), txn("T2", 100, date(2026, 6, 1), contract_no=None)]
    d = doc("x.pdf", counterparties=["우리회사"], ledger_parties=[PARTY_A],
            lines=[DocumentLine(counterparty="우리회사", description="보수")])
    out = link_by_code(txns, {"x.pdf": d})
    assert len(out.ambiguous) == 1  # 원장 거래처 후보가 없으면 애매한 항목도 생기지 않는다


def test_quantity_and_date_window_narrow_candidates():
    t1 = txn("T1", 100, date(2026, 12, 29), contract_no=None).model_copy(update={"quantity": 4000})
    t2 = txn("T2", 100, date(2026, 11, 2), contract_no=None).model_copy(update={"quantity": 10})
    line = DocumentLine(quantity=4000, date=date(2027, 1, 4))  # 거래일 6일 뒤의 검수, 금액 없음
    hit, why = _match_line(line, [t1, t2])
    assert [t.txn_id for t in hit] == ["T1"] and "수량" in why
    far = DocumentLine(date=date(2027, 3, 1))  # 허용 범위 밖, 다른 단서 없음 → 잇지 않는다
    assert _match_line(far, [t1])[0] is None


def test_contract_without_number_links_txns_inside_term():
    txns = [txn("T1", 100, date(2026, 3, 5), contract_no=None), txn("T2", 200, date(2027, 2, 5), contract_no=None)]
    c = doc("c.pdf", kind="contract", counterparties=[PARTY_A], term_from=date(2026, 1, 1), term_to=date(2026, 12, 31))
    out = link_by_code(txns, {"c.pdf": c})
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "contract_term")] and not out.ambiguous


def test_unlinked_documents_are_reported():
    txns = [txn("T1", 100, date(2026, 1, 5))]
    facts = {"e.pdf": doc("e.pdf"), "lost.pdf": doc("lost.pdf"), "p.pdf": doc("p.pdf", kind="policy")}
    result = assemble(txns, [Link("T1", "e.pdf", None, "txn_id", "id")], facts)
    assert [d.file_name for d in result.unlinked_documents] == ["lost.pdf"]  # 공통 문서는 제외


# ── 에이전트 판단 + Code 검증 ─────────────────────────────────────────
def test_check_choice_enforces_seen_sum_and_period():
    txns = {t.txn_id: t for t in [txn("T1", 60, date(2026, 1, 5)), txn("T2", 40, date(2026, 2, 5))]}
    item = Ambiguous("s.pdf", DocumentLine(amount=100, period_from=date(2026, 1, 1), period_to=date(2026, 1, 31)),
                     "")
    seen = {"T1", "T2"}
    assert "합계" in check_choice(item, ["T1"], seen, txns)
    assert "기간" in check_choice(item, ["T1", "T2"], seen, txns)
    assert "보지 않은" in check_choice(item, ["T9"], seen, txns)
    assert check_choice(item, [], seen, txns) is None


def _steps(*steps):
    """에이전트 답을 차례로 돌려주는 가짜 ask. 받은 프롬프트를 기록한다."""
    calls, queue = [], list(steps)

    def ask(instructions, prompt, schema, name):
        calls.append(prompt)
        step = queue.pop(0)
        if isinstance(step, Exception):
            raise step
        return {"query": None, "txn_ids": [], "reason": "r", **step}, 0.001
    return ask, calls


def _q(**kw):
    return {"action": "search", "query": kw}


def test_search_ledger_runs_conditions_as_given():
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 200, date(2026, 2, 5), party=PARTY_B),
            txn("T3", 300, date(2026, 3, 5), ledger="AP")]
    assert [t.txn_id for t in search_ledger({"counterparty": "거래처A ㈜"}, txns)] == ["T1", "T3"]  # 법인 표기만 정리
    assert [t.txn_id for t in search_ledger({"counterparty": "거래처"}, txns)] == []  # 포함으로는 찾지 않는다
    assert [t.txn_id for t in search_ledger({"date_from": "2026-02-01", "amount_max": 250}, txns)] == ["T2"]
    assert [t.txn_id for t in search_ledger({"ledger": "AP", "contract_no": None}, txns)] == ["T3"]


def test_many_results_show_only_count_distribution_and_sum():
    txns = [txn(f"T{i}", 10, date(2026, 1 + i % 12, 1)) for i in range(30)]
    many, few = search_result(txns, 20), search_result(txns[:3], 20)
    assert many["count"] == 30 and many["sum"] == 300 and "rows" not in many and many["by_month"]
    assert [r["txn_id"] for r in few["rows"]] == ["T0", "T1", "T2"] and few["sum"] == 30


def test_search_then_answer_links_after_code_check():
    txns = [txn(f"T{m}", 10, date(2026, m, 28), party=PARTY_B, contract_no=None) for m in range(1, 13)]
    line = DocumentLine(counterparty=PARTY_B, amount=110, period_from=date(2026, 1, 1), period_to=date(2026, 11, 30))
    item = Ambiguous("s.pdf", line, "기간 합계가 원장과 바로 맞지 않음")
    ask, calls = _steps(_q(counterparty=PARTY_B, date_from="2026-01-01", date_to="2026-11-30"),
                        {"action": "answer", "txn_ids": [f"T{m}" for m in range(1, 12)]})
    links, review, usd = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert sorted(lk.txn_id for lk in links) == sorted(f"T{m}" for m in range(1, 12)) and not review
    assert '"sum": 110' in calls[1] and usd == pytest.approx(0.002)


def test_answer_outside_seen_results_or_wrong_sum_is_rejected():
    txns = [txn("T1", 60, date(2026, 1, 5)), txn("T2", 40, date(2026, 1, 9))]
    item = Ambiguous("s.pdf", DocumentLine(amount=100, date=date(2026, 1, 10)), "x")
    ask, _ = _steps({"action": "answer", "txn_ids": ["T1", "T2"]})  # 검색 없이 고름
    links, review, _ = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert not links and "보지 않은" in review[0]["reason"]
    ask, _ = _steps(_q(counterparty=PARTY_A), {"action": "answer", "txn_ids": ["T1"]})
    links, review, _ = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert not links and "합계" in review[0]["reason"] and not review[0]["suggested_txn_ids"]


def test_unverifiable_answer_becomes_suggestion_not_link():
    txns = [txn("T1", 100, date(2026, 1, 20), contract_no=None), txn("T2", 100, date(2026, 2, 20), contract_no=None)]
    item = Ambiguous("s.pdf", DocumentLine(counterparty=PARTY_A, amount=100), "금액이 같은 거래 2건")  # 날짜·기간 없음
    ask, _ = _steps(_q(counterparty=PARTY_A), {"action": "answer", "txn_ids": ["T1"]})
    links, review, _ = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert not links and review[0]["suggested_txn_ids"] == ["T1"] and "제안" in review[0]["reason"]


def test_search_limit_none_and_failures_go_to_review():
    txns = [txn("T1", 60, date(2026, 1, 5))]
    item = Ambiguous("s.pdf", DocumentLine(amount=70, date=date(2026, 1, 5)), "금액이 같은 거래가 없음")
    limit = CFG["search_max"]
    ask, calls = _steps(*[_q(counterparty=PARTY_A)] * (limit + 1), {"action": "none"})
    links, review, _ = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert not links and "없음" in review[0]["reason"] and len(review[0]["searches"]) == limit + 1  # 넘긴 요청은 실행 안 함
    assert "검색 횟수를 다 썼다" in calls[-1]
    ask, _ = _steps(RuntimeError("503"))
    links, review, _ = resolve_by_search([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, ask)
    assert not links and "호출 실패" in review[0]["reason"]


# ── 결과 조립 ─────────────────────────────────────────────────────────
def test_assemble_statuses_bundles_and_common_documents():
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 200, date(2026, 2, 5)),
            txn("T3", 300, date(2026, 3, 5), contract_no=None), txn("T4", 400, date(2026, 4, 5))]
    # c.pdf: 종류는 other지만 문서번호가 원장 계약번호와 같으면 계약서로 본다
    facts = {"c.pdf": doc("c.pdf", kind="other", document_no="K-1"), "e.pdf": doc("e.pdf"),
             "p.pdf": doc("p.pdf", kind="policy"), "x.pdf": doc("x.pdf")}
    links = [Link("T1", "c.pdf", None, "contract_no", "K-1"), Link("T1", "e.pdf", None, "txn_id", "id"),
             Link("T2", "c.pdf", None, "contract_no", "K-1"), Link("T3", "x.pdf", None, "txn_id", "id"),
             Link("T1", "p.pdf", None, "txn_id", "id")]
    result = assemble(txns, links, facts)
    assert result.stats == {"연결됨": 1, "일부만": 2, "없음": 1}
    assert [b.contract_no for b in result.bundles] == ["K-1"] and result.bundles[0].txn_ids == ["T1", "T2"]
    assert [m.txn_id for m in result.unbundled] == ["T3"] and [m.txn_id for m in result.data_requests] == ["T4"]
    assert [d.file_name for d in result.common_documents] == ["p.pdf"]
    assert all(d.file_name != "p.pdf" for b in result.bundles for m in b.matches for d in m.documents)


# ── 실제 입력 (있을 때만, LLM 대신 파일명으로 종류를 정하는 가짜 해석) ─────
def _fake_extract(instructions, prompt, schema, name):
    file_name = prompt.splitlines()[0].removeprefix("파일명: ")
    kind = "policy" if "정책" in file_name else "contract" if "계약" in file_name else "evidence"
    return {"kind": kind, "title": None, "document_no": None, "issued_date": None, "counterparties": [],
            "contract_nos": [], "lines": []}, 0.0


_INPUT_DIRS = sorted(str(p.relative_to(PROJECT_ROOT)) for p in
                     [*(PROJECT_ROOT / "data").glob("set_*/INPUT"), PROJECT_ROOT / "data" / "raw"] if p.is_dir())


@pytest.mark.parametrize("input_dir", _INPUT_DIRS or ["(none)"])
def test_documents_only_matching_covers_every_transaction(input_dir):
    """연결표 없이 원장·문서만으로 돌려도 모든 거래가 빠짐없이 한 번씩 결과에 들어간다 (LLM 없이)."""
    from atech_review.matching.run import run_matching

    txns = cached_intake(PROJECT_ROOT / input_dir)
    result, report = run_matching(txns, PROJECT_ROOT / input_dir, ask=_fake_extract, cache_dir=None)
    assert result.total_transactions == len(txns) == sum(result.stats.values())
    assert all(Path(d.file_name).suffix == ".pdf" for d in result.common_documents)


# ── 줄 기간·줄 종류 · 검증할 수 없는 항목 ─────────────────────────────
def test_month_period_kept_when_month_is_written():
    from atech_review.matching.documents import verify_facts

    raw = {"kind": "evidence", "title": None, "document_no": None, "issued_date": None, "counterparties": [PARTY_A],
           "contract_nos": [], "term_from": None, "term_to": None,
           "lines": [{"kind": "transaction", "counterparty": PARTY_A, "description": "1월 당월 제공", "amount": 18000000,
                      "quantity": None, "date": None, "period_from": "2026-01-01", "period_to": "2026-01-31"},
                     {"kind": "transaction", "counterparty": PARTY_A, "description": "5월", "amount": 18000000,
                      "quantity": None, "date": None, "period_from": "2026-05-01", "period_to": "2026-05-31"},
                     {"kind": "other", "counterparty": PARTY_A, "description": "충당금", "amount": 5000000,
                      "quantity": None, "date": None, "period_from": None, "period_to": None}]}
    text = f"{PARTY_A} 1월 당월 제공 18,000,000 / 충당금 5,000,000"
    facts = verify_facts(raw, text, "x.pdf", [])
    assert facts.lines[0].is_period and facts.lines[0].period_to == date(2026, 1, 31)
    assert not facts.lines[1].is_period  # 원문에 5월이 없으면 기간을 버린다
    assert facts.lines[2].kind == "other"


def test_same_amount_monthly_lines_link_by_period():
    txns = [txn(f"T{m}", 18_000_000, date(2026, m, 28), contract_no=None) for m in range(1, 13)]
    lines = [DocumentLine(counterparty=PARTY_A, amount=18_000_000, period_from=date(2026, m, 1),
                          period_to=date(2026, m, 28 if m == 2 else 30 if m in (4, 6, 9, 11) else 31)) for m in (1, 5)]
    out = link_by_code(txns, {"m.pdf": doc("m.pdf", lines=lines)})
    assert sorted(lk.txn_id for lk in out.links) == ["T1", "T5"] and not out.ambiguous


def test_other_lines_are_not_matched_by_amount():
    """충당금 500만이 우연히 어떤 거래 금액과 같아도 그 거래와 잇지 않는다 (거래처 거래가 여럿이면 문서 단위로 미해결)."""
    txns = [txn("T1", 5_000_000, date(2026, 5, 31), contract_no=None), txn("T2", 9_000_000, date(2026, 6, 30), contract_no=None)]
    line = DocumentLine(counterparty=PARTY_A, amount=5_000_000, kind="other", description="손실충당금")
    out = link_by_code(txns, {"r.pdf": doc("r.pdf", counterparties=[PARTY_A], lines=[line])})
    assert not out.links and [a.line for a in out.ambiguous] == [None]


def test_same_amount_without_date_is_not_verifiable():
    txns = [txn("T1", 100, date(2026, 1, 20), contract_no=None), txn("T2", 100, date(2026, 2, 20), contract_no=None)]
    same = doc("s.pdf", lines=[DocumentLine(counterparty=PARTY_A, amount=100)])  # 같은 금액 2건, 날짜·기간 없음
    out = link_by_code(txns, {"s.pdf": same})
    assert len(out.ambiguous) == 1 and not verifiable(out.ambiguous[0].line, txns[:1], txns)
    dated = DocumentLine(counterparty=PARTY_A, amount=100, date=date(2026, 1, 25))
    assert verifiable(dated, txns[:1], txns)


def test_check_choice_rejects_wrong_date():
    txns = {t.txn_id: t for t in [txn("T1", 100, date(2026, 1, 5)), txn("T2", 100, date(2026, 5, 5))]}
    item = Ambiguous("s.pdf", DocumentLine(amount=100, date=date(2026, 1, 10)), "")
    assert check_choice(item, ["T1"], {"T1", "T2"}, txns) is None
    assert "날짜" in check_choice(item, ["T2"], {"T1", "T2"}, txns)


def test_document_with_only_other_lines_still_links():
    """잔액·충당금만 적힌 평가 문서도 계약번호나 거래처의 유일한 거래로는 잇는다 (금액 비교에만 안 쓴다)."""
    txns = [txn("T1", 150, date(2026, 5, 31))]
    by_no = doc("a.pdf", contract_nos=["K-1"], lines=[DocumentLine(amount=150, kind="other"),
                                                      DocumentLine(amount=45, date=date(2027, 1, 31))])
    out = link_by_code(txns, {"a.pdf": by_no})
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "contract_no")] and not out.ambiguous
    one = [txn("T2", 300, date(2026, 6, 1), contract_no=None)]
    by_party = doc("b.pdf", counterparties=[PARTY_A], lines=[DocumentLine(amount=30, kind="other")])
    out = link_by_code(one, {"b.pdf": by_party})
    assert [lk.txn_id for lk in out.links] == ["T2"]


def test_contract_with_amount_line_links_by_contract_number():
    """계약서에 계약금액 줄이 있고 그 금액이 원장 거래와 같아도, 계약서는 계약 단위로 잇는다."""
    txns = [txn("T1", 360, date(2026, 12, 28))]
    c = doc("c.pdf", kind="contract", document_no="K-1", lines=[DocumentLine(amount=360, description="계약금액")])
    out = link_by_code(txns, {"c.pdf": c})
    assert [(lk.txn_id, lk.method) for lk in out.links] == [("T1", "contract_no")] and not out.ambiguous


def test_one_bundle_per_contract_with_empty_and_shared():
    """계약 = 묶음. 거래 0건 계약도 묶음, 변경계약은 원계약과 한 묶음, 두 계약에 걸린 거래는 두 묶음에 모두."""
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", 200, date(2026, 2, 5), contract_no=None)]
    facts = {"k1.pdf": doc("k1.pdf", kind="contract", document_no="K-1"),
             "k1r.pdf": doc("k1r.pdf", kind="contract", document_no="K-1-R", contract_nos=["K-1", "K-1-R"]),
             "r.pdf": doc("r.pdf", kind="contract", document_no="R-9"),
             "z.pdf": doc("z.pdf", kind="contract", document_no="Z-0"),
             "e.pdf": doc("e.pdf")}
    links = [Link("T1", "k1.pdf", None, "contract_no", "K-1"), Link("T1", "r.pdf", None, "contract_term", "기간"),
             Link("T2", "r.pdf", None, "contract_term", "기간"), Link("T1", "e.pdf", None, "txn_id", "id")]
    result = assemble(txns, links, facts)
    by_no = {b.contract_no: b for b in result.bundles}
    assert sorted(by_no) == ["K-1", "R-9", "Z-0"]  # 계약 3건 (K-1과 변경계약 K-1-R은 하나)
    assert [d.file_name for d in by_no["K-1"].contract_documents] == ["k1.pdf", "k1r.pdf"]
    assert by_no["K-1"].txn_ids == ["T1"] and by_no["R-9"].txn_ids == ["T1", "T2"] and by_no["Z-0"].txn_ids == []
    assert result.bundle_stats == {"묶음": 3, "거래 0건 묶음": 1, "여러 묶음에 든 거래": 1}
    assert result.stats == {"연결됨": 1, "일부만": 1, "없음": 0} and not result.unlinked_documents


def test_negative_ledger_amount_matches_document_amount_by_size():
    """환급·차감: 원장은 음수, 문서는 양수로 적는다. 금액은 크기로 비교한다."""
    txns = [txn("T1", -24, date(2026, 10, 5)), txn("T2", 100, date(2026, 10, 5))]
    line = DocumentLine(amount=24, date=date(2026, 10, 5))
    assert [t.txn_id for t in _match_line(line, txns)[0]] == ["T1"]
    item = Ambiguous("e.pdf", line, "test")
    assert check_choice(item, ["T1"], {"T1"}, {t.txn_id: t for t in txns}) is None
    assert [t.txn_id for t in search_ledger({"amount_min": 24, "amount_max": 24}, txns)] == ["T1"]


def test_amendment_sharing_original_contract_no_joins_one_bundle():
    """변경계약이 원계약 번호를 계약번호로 적으면 원계약과 한 묶음이 된다."""
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", -20, date(2026, 10, 5))]
    facts = {"c.pdf": doc("c.pdf", kind="contract", document_no="K-1", contract_nos=["K-1"]),
             "c-am.pdf": doc("c-am.pdf", kind="contract", document_no="K-1-AM1", contract_nos=["K-1-AM1", "K-1"])}
    links = [Link("T1", "c.pdf", None, "contract_no", "k"), Link("T2", "c-am.pdf", None, "contract_no", "k")]
    result = assemble(txns, links, facts)
    assert len(result.bundles) == 1 and result.bundles[0].txn_ids == ["T1", "T2"]
    assert {d.file_name for d in result.bundles[0].contract_documents} == {"c.pdf", "c-am.pdf"}


def test_amendment_numbered_from_the_original_joins_without_citing_it():
    """변경계약 번호가 원계약 번호에 꼬리를 붙인 것이면(K-1-AM1) 본문에 원계약 번호가 따로 없어도 한 묶음이다.
    번호가 비슷할 뿐인 다른 계약(K-10)은 합치지 않는다."""
    txns = [txn("T1", 100, date(2026, 1, 5)), txn("T2", -20, date(2026, 10, 5)), txn("T3", 50, date(2026, 3, 5))]
    facts = {"c.pdf": doc("c.pdf", kind="contract", document_no="K-1", contract_nos=["K-1"]),
             "c-am.pdf": doc("c-am.pdf", kind="contract", document_no="K-1-AM1", contract_nos=["K-1-AM1"]),
             "k10.pdf": doc("k10.pdf", kind="contract", document_no="K-10", contract_nos=["K-10"])}
    links = [Link("T1", "c.pdf", None, "contract_no", "k"), Link("T2", "c-am.pdf", None, "contract_no", "k"),
             Link("T3", "k10.pdf", None, "contract_no", "k")]
    by_no = {b.contract_no: b for b in assemble(txns, links, facts).bundles}
    assert sorted(by_no) == ["K-1", "K-10"]
    assert by_no["K-1"].txn_ids == ["T1", "T2"] and by_no["K-10"].txn_ids == ["T3"]


def test_linked_document_of_unknown_kind_stays_in_bundle():
    """종류를 정하지 못한 문서(other)도 거래에 이어졌으면 묶음에 남아 2번이 본다 (조용히 빠지지 않는다)."""
    txns = [txn("T1", 100, date(2026, 1, 5))]
    facts = {"c.pdf": doc("c.pdf", kind="contract", document_no="K-1"), "price.pdf": doc("price.pdf", kind="other")}
    links = [Link("T1", "c.pdf", None, "contract_no", "k"), Link("T1", "price.pdf", None, "contract_no", "k")]
    result = assemble(txns, links, facts)
    assert [d.file_name for d in result.bundles[0].other_documents] == ["price.pdf"]
    assert not result.unlinked_documents


def test_numberless_framework_contract_links_the_partys_year_transactions():
    """계약번호·기간이 없는 기본 계약(연간 유지보수 한도)은 그 거래처의 계약 연도·계약일 이후 거래 전부에 잇는다."""
    txns = [txn("T1", 485, date(2026, 12, 4), contract_no=None, ledger="AP"),
            txn("T2", 492, date(2026, 12, 15), contract_no=None, ledger="AP"),
            txn("T0", 100, date(2026, 10, 1), contract_no=None, ledger="AP")]  # 계약일 전
    c = doc("c.pdf", kind="contract", counterparties=[PARTY_A], issued_date=date(2026, 11, 20),
            lines=[DocumentLine(amount=1500, kind="contract_term", description="연간 한도")])
    out = link_by_code(txns, {"c.pdf": c})
    assert sorted(lk.txn_id for lk in out.links) == ["T1", "T2"] and not out.ambiguous
    assert all(lk.method == "contract_term" for lk in out.links)


def test_numberless_contract_rule_does_not_apply_when_numbers_or_other_contracts_exist():
    base = dict(kind="contract", counterparties=[PARTY_A], issued_date=date(2026, 11, 20))
    numbered = [txn("T1", 485, date(2026, 12, 4), contract_no="K-1", ledger="AP"),
                txn("T2", 492, date(2026, 12, 15), contract_no="K-1", ledger="AP")]
    out = link_by_code(numbered, {"c.pdf": doc("c.pdf", **base)})  # 원장에 계약번호가 있으면 이 규칙을 쓰지 않는다
    assert not out.links
    plain = [txn("T1", 485, date(2026, 12, 4), contract_no=None, ledger="AP"),
             txn("T2", 492, date(2026, 12, 15), contract_no=None, ledger="AP")]
    two = {"c.pdf": doc("c.pdf", **base), "d.pdf": doc("d.pdf", **base)}  # 같은 거래처에 번호 없는 계약서가 둘
    out = link_by_code(plain, two)
    assert not out.links and len(out.ambiguous) == 2
