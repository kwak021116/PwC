"""1번 매칭: 에이전트 해석의 원문 대조, Code 연결, 에이전트 판단 검증, 결과 조립. 실제 LLM은 호출하지 않는다."""

from datetime import date
from pathlib import Path

import pytest

from atech_review.config import PROJECT_ROOT, load_settings, load_yaml
from atech_review.matching.assemble import assemble
from atech_review.matching.documents import find_txn_ids, has_date, has_number, verify_facts
from atech_review.matching.link import Ambiguous, Link, _match_line, link_by_code
from atech_review.matching.resolve import check_choice, resolve_ambiguous
from atech_review.matching_schema import DocumentFacts, DocumentLine
from atech_review.schema import SourceRef, Transaction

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
    assert [(a.file_name, sorted(a.candidates)) for a in out.ambiguous] == [("w2.pdf", ["T1", "T2"])]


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


def test_zero_amount_line_is_not_verifiable():
    """'장려금 미반영 / 0' 같은 줄은 금액으로 못 잇고, 고른 답을 검증할 수도 없어 에이전트에게 고르게 하지 않는다."""
    txns = [txn("T1", 100, date(2026, 1, 20), contract_no=None), txn("T2", 100, date(2026, 2, 20), contract_no=None)]
    note = DocumentLine(counterparty=PARTY_A, amount=0, description="장려금 미반영")
    blank = DocumentLine(amount=0, description="거래처 없는 기록 없음 확인")
    out = link_by_code(txns, {"s.pdf": doc("s.pdf", kind="summary", lines=[note, blank])})
    assert not out.links and len(out.ambiguous) == 1 and sorted(out.ambiguous[0].candidates) == ["T1", "T2"]
    assert not out.ambiguous[0].checkable
    by_id = {t.txn_id: t for t in txns}
    assert check_choice(out.ambiguous[0], ["T1", "T2"], by_id) is None  # 금액 0은 합계를 따지지 않는다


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
    assert not out.links and sorted(out.ambiguous[0].candidates) == ["T1", "T2"] and not out.ambiguous[0].checkable


# ── 이름 찾기 · 수량·날짜 범위 · 계약 기간 · 연결 안 된 문서 보고 ──────────
def test_ledger_names_found_by_code_become_candidates():
    """에이전트가 자사 이름만 뽑아도, Code가 원문·파일명에서 찾은 원장 거래처로 후보를 잡는다."""
    from atech_review.matching.documents import find_ledger_parties

    assert find_ledger_parties("수신: 우리회사", f"{PARTY_A}_확인서.pdf", [PARTY_A, PARTY_B]) == [PARTY_A]
    txns = [txn("T1", 100, date(2026, 12, 29), contract_no=None), txn("T2", 100, date(2026, 6, 1), contract_no=None)]
    d = doc("x.pdf", counterparties=["우리회사"], ledger_parties=[PARTY_A],
            lines=[DocumentLine(counterparty="우리회사", description="보수")])
    out = link_by_code(txns, {"x.pdf": d})
    assert sorted(out.ambiguous[0].candidates) == ["T1", "T2"]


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
def test_check_choice_enforces_candidates_sum_and_period():
    txns = {t.txn_id: t for t in [txn("T1", 60, date(2026, 1, 5)), txn("T2", 40, date(2026, 2, 5))]}
    item = Ambiguous("s.pdf", DocumentLine(amount=100, period_from=date(2026, 1, 1), period_to=date(2026, 1, 31)),
                     ["T1", "T2"], "")
    assert "합계" in check_choice(item, ["T1"], txns)
    assert "기간" in check_choice(item, ["T1", "T2"], txns)
    assert "후보" in check_choice(item, ["T9"], txns)
    assert check_choice(item, [], txns) is None


def _answers(*pairs):
    return {"answers": [{"item_id": i, "txn_ids": ids, "reason": "r"} for i, ids in pairs]}


def test_resolve_batches_per_document_and_retries_only_failed_items():
    txns = [txn("T1", 60, date(2026, 1, 5)), txn("T2", 40, date(2026, 1, 9)), txn("T3", 70, date(2026, 1, 9))]
    a = Ambiguous("s.pdf", DocumentLine(amount=100), ["T1", "T2"], "금액이 같은 거래가 없음")
    b = Ambiguous("s.pdf", DocumentLine(amount=70), ["T3"], "x")
    c = Ambiguous("o.pdf", DocumentLine(amount=70), ["T3"], "x")
    facts = {"s.pdf": doc("s.pdf"), "o.pdf": doc("o.pdf")}
    calls = []

    def fake_ask(instructions, prompt, schema, name):
        calls.append(prompt)
        if "previous_answer_failed" in prompt:  # 재시도: 실패한 a만 한 건씩
            return _answers((0, ["T1", "T2"])), 0.001
        if "s.pdf" in prompt.splitlines()[0]:  # 같은 문서의 a·b는 한 묶음 (a는 합계가 틀림)
            return _answers((0, ["T1"]), (1, ["T3"])), 0.001
        return _answers((2, ["T3"])), 0.001

    links, unresolved, usd = resolve_ambiguous([a, b, c], facts, {}, txns, CFG, fake_ask)
    assert sorted((lk.file_name, lk.txn_id) for lk in links) == [
        ("o.pdf", "T3"), ("s.pdf", "T1"), ("s.pdf", "T2"), ("s.pdf", "T3")]
    assert not unresolved and len(calls) == 3 and usd == pytest.approx(0.003)  # 묶음 2번 + 재시도 1번
    assert "합계" in next(p for p in calls if "previous_answer_failed" in p)


def test_resolve_failures_do_not_stop_the_run():
    txns = [txn("T1", 60, date(2026, 1, 5))]
    item = Ambiguous("s.pdf", DocumentLine(amount=60), ["T1"], "x")

    def always_wrong(*_):
        return _answers((0, ["T9"])), 0.0

    links, unresolved, _ = resolve_ambiguous([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, always_wrong)
    assert not links and "후보" in unresolved[0]["reason"]

    def overloaded(*_):
        raise RuntimeError("503")

    links, unresolved, _ = resolve_ambiguous([item, item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, overloaded)
    assert not links and len(unresolved) == 2 and "호출 실패" in unresolved[0]["reason"]

    def missing_answer(*_):
        return {"answers": []}, 0.0

    _, unresolved, _ = resolve_ambiguous([item], {"s.pdf": doc("s.pdf")}, {}, txns, CFG, missing_answer)
    assert "답이 없음" in unresolved[0]["reason"]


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
    from atech_review.normalize import normalize

    data_dir = PROJECT_ROOT / input_dir
    settings = load_settings()
    if not all((data_dir / name).is_file() for name in settings["files"].values()):
        pytest.skip("Shared course inputs are not included in Git.")
    data = normalize(data_dir, settings["files"], settings["closing_date"].year, load_yaml("columns.yaml"))
    result, report = run_matching(data.sales + data.expenses, data_dir, ask=_fake_extract, cache_dir=None)
    assert result.total_transactions == len(data.sales) + len(data.expenses) == sum(result.stats.values())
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
    assert not out.links and [a.checkable for a in out.ambiguous] == [False]


def test_unverifiable_items_are_not_sent_to_agent():
    txns = [txn("T1", 100, date(2026, 1, 20), contract_no=None), txn("T2", 100, date(2026, 2, 20), contract_no=None)]
    same = doc("s.pdf", lines=[DocumentLine(counterparty=PARTY_A, amount=100)])  # 같은 금액 2건, 날짜·기간 없음
    out = link_by_code(txns, {"s.pdf": same})
    assert [a.checkable for a in out.ambiguous] == [False]

    def never(*a, **k):
        raise AssertionError("검증할 수 없는 항목을 에이전트에게 물음")

    links, unresolved, _ = resolve_ambiguous(out.ambiguous, {"s.pdf": same}, {}, txns,
                                             {"resolve_batch_size": 10, "resolve_workers": 2, "max_candidates": 80,
                                              "resolve_retries": 1, "prompts": {"resolve": ""}}, never)
    assert not links and "검증할 단서" in unresolved[0]["reason"]


def test_check_choice_rejects_wrong_date():
    txns = {t.txn_id: t for t in [txn("T1", 100, date(2026, 1, 5)), txn("T2", 100, date(2026, 5, 5))]}
    item = Ambiguous("s.pdf", DocumentLine(amount=100, date=date(2026, 1, 10)), ["T1", "T2"], "")
    assert check_choice(item, ["T1"], txns) is None
    assert "날짜" in check_choice(item, ["T2"], txns)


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
