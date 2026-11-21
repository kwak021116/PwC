"""2번 계약·증빙 검토: 원문 대조, Code 판정, 에이전트 판단 검증, 전체 흐름. 실제 LLM은 호출하지 않는다."""

from datetime import date

import pytest

from atech_review.config import PROJECT_ROOT, load_yaml
from atech_review.contract_review.checks import (
    ReviewUnit,
    check_accuracy,
    check_consideration,
    check_cutoff,
    check_occurrence,
    judgment_targets,
)
from atech_review.contract_review.judge import check_judgment, judge_unit
from atech_review.contract_review.reading import has_rate, verify_reading
from atech_review.contract_review_schema import ContractTerm, DocumentReading, EvidenceEvent, Quote
from atech_review.matching_schema import DocumentRef, MatchBasis, TxnMatch
from atech_review.schema import SourceRef, Transaction

CFG = load_yaml("contract_review.yaml")
CLOSING = date(2026, 12, 31)

# ── 테스트용 가상 값 ───────────────────────────────────────────────────
# 아래 이름·번호·금액·문구는 모두 테스트를 위해 지어낸 값이다. 실제 데이터 세트와 관계없고,
# 검토 코드(backend/src)는 어떤 거래처·번호도 직접 쓰지 않는다. 값을 바꿔도 테스트의 뜻은 같아야 한다.
PARTY = "거래처A"
# 전표번호 T1, T2 ... / 계약번호 K-1 / 파일명 c.pdf(계약서) e.pdf·e2.pdf(증빙) 도 같은 가상 값이다.


def txn(txn_id, amount, d, quantity=None, ledger="AR"):
    return Transaction(txn_id=txn_id, ledger=ledger, date=d, counterparty_code="C1", counterparty_name=PARTY,
                       amount=amount, quantity=quantity, contract_no="K-1",
                       source=SourceRef(file="l.xlsx", sheet="s", row=6))


def unit(txns, evidence=("e.pdf",)):
    docs = [DocumentRef(file_name="c.pdf", role="contract")] + [DocumentRef(file_name=f, role="evidence")
                                                                for f in evidence]
    status = "linked" if evidence else "partial"
    matches = {t.txn_id: TxnMatch(txn_id=t.txn_id, ledger=t.ledger, contract_no="K-1", documents=docs, status=status,
                                  basis=[MatchBasis(method="contract_no", detail="K-1")]) for t in txns}
    return ReviewUnit(review_id="계약 K-1", contract_no="K-1", counterparty_names=[PARTY], txns=txns,
                      matches=matches, contract_files=["c.pdf"], evidence_files=list(evidence))


def term(n, category, **kw):
    return ContractTerm(term_id=f"c.pdf#{n}", category=category, summary="s",
                        quote=Quote(file_name="c.pdf", page=1, text="q"), **kw)


def event(kind, d, f="e.pdf", **kw):
    return EvidenceEvent(event=kind, date=d, quote=Quote(file_name=f, page=1, text="q"), **kw)


# ── 원문 대조 ─────────────────────────────────────────────────────────
def test_verify_reading_keeps_only_quotes_and_values_in_source():
    pages = {1: "제1조 목적", 2: "제6조 최종 검수승인 시점에 납품이 완료된다. 기준금액 5,000,000원 초과 시 3%"}
    raw = {"terms": [
        {"category": "recognition", "summary": "검수 시 인식", "trigger": "acceptance", "consideration": None,
         "right": None, "amount": None, "rate": None, "base": None, "period_from": None, "period_to": None,
         "quote": "최종 검수승인 시점에 납품이 완료된다", "page": 1},  # 페이지가 틀려도 실제 페이지로 고친다
        {"category": "consideration", "summary": "장려금", "trigger": None, "consideration": "volume_incentive",
         "right": None, "amount": 5_000_000, "rate": 0.05, "base": "total", "period_from": None, "period_to": None,
         "quote": "기준금액 5,000,000원 초과 시 3%", "page": 2},  # 율 0.05는 원문에 없다
        {"category": "other", "summary": "환각", "trigger": None, "consideration": None, "right": None,
         "amount": None, "rate": None, "base": None, "period_from": None, "period_to": None,
         "quote": "원문에 없는 문장입니다", "page": 2},
    ], "events": [{"event": "acceptance", "date": "2027-01-04", "amount": None, "quantity": None,
                   "quote": "제6조", "page": 2}]}
    r = verify_reading(raw, pages, "c.pdf")
    assert [t.quote.page for t in r.terms] == [2, 2] and r.terms[1].amount == 5_000_000 and r.terms[1].rate is None
    assert not r.events  # 사건 날짜가 원문에 없다
    assert len(r.warnings) == 3
    assert has_rate("적용률 3%", 0.03) and has_rate("2.5 % 적용", 0.025) and not has_rate("30%", 0.03)


def test_long_documents_are_read_in_page_chunks():
    from atech_review.contract_review.reading import page_chunks, read_document

    assert page_chunks({1: "a" * 10, 2: "b" * 10, 3: "c" * 30}, 25) == [[1, 2], [3]]
    assert page_chunks({1: "a" * 40}, 25) == [[1]]
    pages = {1: "출고일 2026-12-01", 2: "출고일 2026-12-02"}

    class FakePdf:  # read_pdf 대신 쓰는 가상 문서
        name = "e.pdf"

    calls = []

    def fake_ask(instructions, prompt, schema, name):
        calls.append(prompt)
        day = "2026-12-01" if "1~1쪽" in prompt else "2026-12-02"
        return {"terms": [], "events": [{"event": "shipment", "date": day, "amount": None, "quantity": None,
                                         "description": None, "period_from": None, "period_to": None,
                                         "quote": f"출고일 {day}", "page": None}]}, 0.001

    import atech_review.contract_review.reading as reading_mod
    from atech_review.evidence_schema import DocumentPage, DocumentRecord

    original = reading_mod.read_pdf
    reading_mod.read_pdf = lambda _: DocumentRecord(document_id="e.pdf", file_name="e.pdf",
                                                    pages=[DocumentPage(page=n, text=t) for n, t in pages.items()])
    try:
        r, _, usd = read_document(FakePdf(), {**CFG, "chunk_chars": 10}, fake_ask, cache_dir=None)
    finally:
        reading_mod.read_pdf = original
    assert len(calls) == 2 and usd == pytest.approx(0.002)
    assert [(e.date.day, e.quote.page) for e in r.events] == [(1, 1), (2, 2)]


def test_event_quotes_from_table_cells_or_date_line():
    """표의 여러 칸을 이어 적은 인용은 조각별로, 그래도 없으면 날짜가 적힌 원문 줄로 확인한다."""
    pages = {1: "출고일\n2026-12-29\n수량\n4,000 EA\n선적일 2026.12.30 확인"}
    raw = {"terms": [], "events": [
        {"event": "shipment", "date": "2026-12-29", "amount": None, "quantity": 4000,
         "quote": "출고일 2026-12-29; 수량 4,000 EA", "page": 1},
        {"event": "shipment", "date": "2026-12-30", "amount": None, "quantity": None,
         "quote": "On board 2026-12-30", "page": 1},
    ]}
    r = verify_reading(raw, pages, "e.pdf")
    assert [e.quote.text for e in r.events] == ["출고일 2026-12-29 … 수량 4,000 EA", "선적일 2026.12.30 확인"]
    assert r.events[0].quantity == 4000 and not r.warnings


# ── Code 판정 ─────────────────────────────────────────────────────────
def test_occurrence_and_accuracy():
    t1, t2 = txn("T1", 1_000, date(2026, 5, 1)), txn("T2", 2_000, date(2026, 6, 1))
    found = {"e.pdf": {1: "공급가액 1,000원"}}
    assert [f.status for f in check_accuracy(unit([t1, t2]), found, {}, [])] == ["ok", "insufficient"]
    assert [f.status for f in check_occurrence(unit([t1], evidence=()))] == ["insufficient"]


def test_accuracy_flags_different_evidence_amount_and_unit_price():
    t1 = txn("T1", 2_000, date(2026, 6, 1), quantity=10).model_copy(update={"unit_price": 200})
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("delivery", date(2026, 6, 1), amount=1_800, quantity=10),
        event("delivery", date(2026, 7, 1), amount=900, quantity=5)])}
    price = term(1, "consideration", consideration="unit_price", amount=180)
    found = check_accuracy(unit([t1]), {"e.pdf": {1: "x"}}, readings, [price])
    assert [(f.status, f.values) for f in found] == [
        ("issue", {"ledger_unit_price": 200, "contract_unit_price": 180, "quantity": 10}),
        ("issue", {"ledger_amount": 2_000, "evidence_amount": 1_800})]  # 수량이 같은 사건의 금액과 비교


def test_cutoff_compares_condition_date_with_closing():
    t1, t2 = txn("T1", 100, date(2026, 12, 29), quantity=10), txn("T2", 200, date(2026, 12, 20), quantity=20)
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("acceptance", date(2027, 1, 4), quantity=10), event("acceptance", date(2026, 12, 22), quantity=20),
        event("shipment", date(2026, 12, 28))])}
    found = check_cutoff(unit([t1, t2]), [term(1, "recognition", trigger="acceptance")], readings, CLOSING)
    assert [(f.txn_ids[0], f.status) for f in found] == [("T1", "issue"), ("T2", "ok")]
    assert found[0].values["condition_date"] == "2027-01-04"
    shipped_only = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("shipment", date(2026, 12, 28))])}
    assert check_cutoff(unit([t1]), [term(1, "recognition", trigger="acceptance")], shipped_only,
                        CLOSING)[0].status == "insufficient"


def test_cutoff_without_condition_uses_customer_side_events():
    """조건이 없으면: 고객 수령·검수·완료가 결산일 전이면 적정, 이행이 모두 결산일 후면 오류 의심."""
    received = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("delivery", date(2026, 12, 20))])}
    late = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("completion", date(2027, 1, 5))])}
    t1 = txn("T1", 1, date(2026, 12, 18))
    assert check_cutoff(unit([t1]), [], received, CLOSING)[0].status == "ok"
    assert check_cutoff(unit([t1]), [], late, CLOSING)[0].status == "issue"


def test_cutoff_without_any_recognition_condition_requests_it():
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("shipment", date(2026, 12, 30))])}
    found = check_cutoff(unit([txn("T1", 1, date(2026, 12, 28))]), [], readings, CLOSING)
    assert [f.status for f in found] == ["insufficient"] and "출고·선적 2026-12-30" in found[0].summary


def test_cutoff_uses_last_stage_of_multi_step_condition():
    """인도 후 검수가 조건이면 검수일로 본다. 검수 증빙이 없어도 앞 단계(인도)가 이미 결산일 후면 오류 의심."""
    steps = [term(1, "recognition", trigger="delivery"), term(2, "recognition", trigger="acceptance")]
    t1 = txn("T1", 100, date(2026, 12, 28))
    both = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("delivery", date(2026, 12, 29)), event("acceptance", date(2027, 1, 3))])}
    late_delivery = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("delivery", date(2027, 1, 2))])}
    early_delivery = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("delivery", date(2026, 12, 29))])}
    assert check_cutoff(unit([t1]), steps, both, CLOSING)[0].values["condition_date"] == "2027-01-03"
    assert check_cutoff(unit([t1]), steps, late_delivery, CLOSING)[0].status == "issue"
    assert check_cutoff(unit([t1]), steps, early_delivery, CLOSING)[0].status == "insufficient"


def test_cutoff_service_period_crossing_closing():
    service = [term(1, "recognition", trigger="service_period")]
    t1 = txn("T1", 1_200, date(2026, 12, 1), ledger="AP")
    crossing = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("service_period", date(2026, 12, 1), period_from=date(2026, 12, 1), period_to=date(2027, 11, 30))])}
    found = check_cutoff(unit([t1]), service, crossing, CLOSING)[0]
    assert found.status == "issue" and found.values["period_to"] == "2027-11-30"
    assert check_cutoff(unit([t1]), service, {}, CLOSING) == []  # 기간이 문장으로만 있으면 에이전트 판단으로


def test_period_crossing_closing_is_flagged_whatever_the_condition():
    """선급 연간 용역처럼 대가의 기간이 결산일을 넘으면, 인식 조건이 무엇이든 결산일 후 기간분을 검토한다."""
    from atech_review.contract_review.reading import has_month

    assert has_month("잔여 기간 2027년 1월~9월", date(2027, 9, 30)) and not has_month("2026년 9월", date(2027, 9, 30))
    prepaid = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event(
        "service_period", date(2027, 9, 30), period_from=date(2026, 10, 1), period_to=date(2027, 9, 30))])}
    found = check_cutoff(unit([txn("T1", 48, date(2026, 10, 1), ledger="AP")]),
                         [term(1, "recognition", trigger="completion")], prepaid, CLOSING)
    assert found[0].status == "issue" and found[0].values["period_from"] == "2026-10-01"
    remaining = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event(  # 남은(미제공) 기간만 따로 적힌 경우
        "service_period", date(2027, 9, 30), period_from=date(2027, 1, 1), period_to=date(2027, 9, 30))])}
    assert check_cutoff(unit([txn("T1", 48, date(2026, 10, 1), ledger="AP")]),
                        [term(1, "recognition", trigger="service_period")], remaining, CLOSING)[0].status == "issue"


def test_accuracy_by_contract_unit_price_times_quantity():
    t1 = txn("T1", 1_920, date(2026, 12, 29), quantity=80)
    price = term(1, "consideration", consideration="unit_price", amount=24)
    assert check_accuracy(unit([t1]), {"e.pdf": {1: "80대 합격"}}, {}, [price])[0].status == "ok"


def test_event_narrowing_is_per_document():
    """금액이 적힌 문서의 행 좁히기가 금액 없는 다른 문서(검수서 등)의 사건을 지우지 않는다."""
    accept = [term(1, "recognition", trigger="acceptance")]
    docs = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("shipment", date(2026, 12, 29), amount=100)]),
            "e2.pdf": DocumentReading(file_name="e2.pdf", events=[event("acceptance", date(2027, 1, 4), f="e2.pdf")])}
    found = check_cutoff(unit([txn("T1", 100, date(2026, 12, 29))], evidence=("e.pdf", "e2.pdf")), accept, docs,
                         CLOSING)
    assert found[0].status == "issue"


def test_cutoff_conflicting_evidence_dates_across_closing():
    accept = [term(1, "recognition", trigger="acceptance")]
    two = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("acceptance", date(2026, 12, 30))]),
           "e2.pdf": DocumentReading(file_name="e2.pdf", events=[event("acceptance", date(2027, 1, 6), f="e2.pdf")])}
    found = check_cutoff(unit([txn("T1", 1, date(2026, 12, 29))], evidence=("e.pdf", "e2.pdf")), accept, two, CLOSING)
    # 같은 단계 증빙의 날짜가 결산일 앞뒤로 갈리면 상충: 어느 쪽도 고르지 않고 자료 부족
    assert [(f.status, f.txn_ids) for f in found] == [("insufficient", ["T1"])] and "상충" in found[0].summary


def test_recurring_event_with_period_satisfies_condition():
    rows = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("delivery", date(2026, 12, 31), period_from=date(2026, 1, 1), period_to=date(2026, 12, 31))])}
    found = check_cutoff(unit([txn("T1", 1, date(2026, 6, 22))]), [term(1, "recognition", trigger="delivery")],
                         rows, CLOSING)
    assert found[0].status == "ok"


def test_event_rows_are_narrowed_to_the_transaction():
    """여러 거래가 적힌 명세서: 금액이 같은 행, 그중 거래일에 가까운 행만 이 거래의 사건으로 본다."""
    t1 = txn("T1", 100, date(2026, 3, 20))
    rows = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("delivery", date(2026, 2, 20), amount=100), event("delivery", date(2026, 3, 20), amount=100),
        event("delivery", date(2026, 3, 21), amount=70)])}
    found = check_cutoff(unit([t1]), [term(1, "recognition", trigger="delivery")], rows, CLOSING)[0]
    assert found.status == "ok" and "2026-03-20" in found.summary


def test_judgment_targets_only_nature_changing_terms():
    other = [term(1, "recognition", trigger="other")]
    assert check_cutoff(unit([txn("T1", 1, date(2026, 1, 1))]), other, {}, CLOSING) == []
    assert judgment_targets(other, other) == other
    terms = [term(2, "right_obligation", right="repurchase"), term(3, "right_obligation", right="warranty"),
             term(4, "consideration", consideration="return")]
    assert [t.term_id for t in judgment_targets(terms, [])] == ["c.pdf#2"]


def test_volume_incentive_and_limit():
    txns = [txn("T1", 600, date(2026, 3, 1)), txn("T2", 600, date(2026, 9, 1)), txn("T3", 900, date(2027, 2, 1))]
    period = term(9, "period", period_from=date(2026, 1, 1), period_to=date(2026, 12, 31))
    total = term(1, "consideration", consideration="volume_incentive", amount=1_000, rate=0.03, base="total")
    excess = term(2, "consideration", consideration="volume_incentive", amount=1_000, rate=0.03, base="excess")
    found = check_consideration(unit(txns), [period, total, excess])
    assert [(f.status, f.values["obligation"]) for f in found] == [("issue", 36), ("issue", 6)]
    assert found[0].txn_ids == ["T1", "T2"]  # 계약 기간 밖의 거래는 빼고 센다
    limit = term(3, "consideration", consideration="limit", amount=1_500)
    assert check_consideration(unit(txns[:2]), [limit])[0].status == "ok"
    assert check_consideration(unit(txns), [limit])[0].values["excess"] == 600
    no_rate = term(4, "consideration", consideration="volume_incentive", amount=1_000)
    assert check_consideration(unit(txns), [no_rate])[0].status == "insufficient"


# ── 에이전트 판단 + Code 검증 ─────────────────────────────────────────
def _item(**kw):
    base = {"assertion": "classification", "status": "ok", "txn_ids": ["T1"], "summary": "s",
            "term_ids": ["c.pdf#1"], "evidence_files": [], "values": [], "missing_item": None,
            "expected_treatment": "asset", "recorded_treatment": "revenue", "split_required": False}
    return base | kw


def test_check_judgment_rejects_out_of_scope_answers():
    u = unit([txn("T1", 1, date(2026, 1, 1))])
    terms = [term(1, "right_obligation", right="repurchase")]
    raw = {"findings": [_item(), _item(txn_ids=["T9"]), _item(term_ids=["x#1"]), _item(evidence_files=["z.pdf"]),
                        _item(status="insufficient"), _item(values=[{"name": "rate", "value": "0.1"}])]}
    findings, errors = check_judgment(raw, u, terms)
    assert len(findings) == 2 and findings[1].values["rate"] == 0.1 and len(errors) == 4
    assert findings[0].decided_by == "agent" and findings[0].evidence[0].file_name == "c.pdf"


def test_judgment_keeps_only_assertions_it_was_asked_for():
    from atech_review.contract_review.judge import allowed_assertions

    u = unit([txn("T1", 1, date(2026, 1, 1))])
    terms = [term(1, "right_obligation", right="lease")]
    raw = {"findings": [_item(), _item(assertion="cutoff")]}  # 코드가 정하지 못한 인식 조건이 없으면 기간귀속은 버림
    findings, errors = check_judgment(raw, u, terms, allowed_assertions(terms))
    assert [f.assertion for f in findings] == ["classification"] and not errors
    always = {"classification", "valuation", "completeness"}  # 쟁점 검토는 모든 검토 단위에 같은 질문
    assert allowed_assertions([]) == always
    assert allowed_assertions([term(2, "recognition", trigger="other")]) == always | {"cutoff"}


def test_agent_cutoff_status_is_decided_by_code_from_condition_date():
    """에이전트가 '적정'이라 써도, 고른 충족일이 결산일 후면 Code가 오류 의심으로 정한다. 증빙에 없는 날짜는 거절."""
    t1, t2 = txn("T1", 1, date(2026, 12, 29)), txn("T2", 1, date(2026, 12, 29))
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("shipment", date(2027, 1, 4))])}
    terms = [term(1, "recognition", trigger="shipment")]
    ok_but_late = _item(assertion="cutoff", status="ok", txn_ids=["T1", "T2"],
                        values=[{"name": "condition_date", "value": "2027-01-04"}])
    findings, errors = check_judgment({"findings": [ok_but_late]}, unit([t1, t2]), terms, None, readings, CLOSING)
    assert [(f.status, f.txn_ids) for f in findings] == [("issue", ["T1", "T2"])] and not errors
    made_up = _item(assertion="cutoff", status="ok", term_ids=[], values=[{"name": "condition_date",
                                                                          "value": "2026-12-15"}])
    findings, errors = check_judgment({"findings": [made_up]}, unit([t1]), terms, None, readings, CLOSING)
    assert not findings and "사건일·기간에 없음" in errors[0]


def test_crossing_rule_applies_only_to_service_periods():
    window = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event(  # 결산일을 넘는 검수 시험 기간
        "acceptance", date(2026, 12, 30), period_from=date(2026, 12, 28), period_to=date(2027, 1, 8))])}
    found = check_cutoff(unit([txn("T1", 1, date(2026, 12, 28))]), [term(1, "recognition", trigger="acceptance")],
                         window, CLOSING)
    assert found[0].status == "ok"


def test_judge_unit_retries_with_errors_then_flags_human():
    u = unit([txn("T1", 1, date(2026, 1, 1))])
    terms = [term(1, "right_obligation", right="consignment")]
    prompts = []

    def fixed_on_retry(instructions, prompt, schema, name):
        prompts.append(prompt)
        return {"findings": [_item(txn_ids=["T1"] if len(prompts) > 1 else ["T9"])]}, 0.001

    findings, human, usd = judge_unit(u, terms, terms, {}, [], CFG, fixed_on_retry)
    assert len(findings) == 1 and human is None and usd == pytest.approx(0.002)
    assert "검증에 실패한 이유" in prompts[1]

    def always_wrong(*_):
        return {"findings": [_item(txn_ids=["T9"])]}, 0.0

    findings, human, _ = judge_unit(u, terms, terms, {}, [], CFG, always_wrong)
    assert not findings and "통과하지 못함" in human


# ── 실제 입력 (있을 때만, LLM 대신 빈 답을 주는 가짜) ─────────────────
def _empty_ask(instructions, prompt, schema, name):
    if name == "document_facts":
        return {"kind": "evidence", "title": None, "document_no": None, "issued_date": None, "counterparties": [],
                "contract_nos": [], "term_from": None, "term_to": None, "lines": []}, 0.0
    return {"terms": [], "events": []} if name == "document_reading" else {"findings": []}, 0.0


def test_review_runs_on_raw_inputs_without_llm():
    from conftest import cached_intake

    from atech_review.contract_review.run import run_contract_review
    from atech_review.matching.run import run_matching

    data_dir = PROJECT_ROOT / "data" / "raw"
    txns = cached_intake(data_dir)
    matching, _ = run_matching(txns, data_dir, ask=_empty_ask, cache_dir=None)
    result, report = run_contract_review(txns, matching, data_dir, CLOSING, ask=_empty_ask, cache_dir=None)
    reviewed = {t for r in result.reviews for t in r.txn_ids}
    requested = {t for d in result.data_requests for t in d.txn_ids}
    assert reviewed | requested == {t.txn_id for t in txns} and report.llm_usd == 0


def test_contract_bundle_without_transactions_is_not_reviewed():
    """거래 0건 계약 묶음은 판정할 거래가 없어 검토 단위가 되지 않는다 (사람 검토는 1번 결과로)."""
    from atech_review.contract_review.run import build_units
    from atech_review.matching_schema import ContractBundle, MatchingResult

    t = txn("T1", 1, date(2026, 1, 1))
    m = unit([t]).matches["T1"]
    contract = DocumentRef(file_name="c.pdf", role="contract")
    matching = MatchingResult(bundles=[
        ContractBundle(contract_no="K-1", counterparty_names=[PARTY], contract_documents=[contract],
                       transactions=[t], matches=[m]),
        ContractBundle(contract_no="K-2", contract_documents=[DocumentRef(file_name="c2.pdf", role="contract")]),
    ], total_transactions=1)
    assert [u.review_id for u in build_units([t], matching)] == ["계약 K-1"]


# ── 보완: 성격·분류 상태, 충족일 범위, 진행 기준, 기간 단위 증빙, 부가세 ─────────────
def test_classification_status_is_decided_by_code_from_treatments():
    """에이전트가 'ok'로 답해도 기대 처리와 원장 처리가 다르면 오류 의심.
    분리가 필요한데 배분 가격이 없으면 자료 부족."""
    u = unit([txn("T1", 1, date(2026, 1, 1)), txn("T2", 1, date(2026, 1, 1), ledger="AP")])
    terms = [term(1, "right_obligation", right="other")]
    raw = {"findings": [
        _item(txn_ids=["T1"], expected_treatment="revenue", recorded_treatment="revenue"),
        _item(txn_ids=["T1"], expected_treatment="revenue", recorded_treatment="revenue", split_required=True),
        _item(txn_ids=["T2"], expected_treatment="asset", recorded_treatment="expense"),
        _item(txn_ids=["T1"], recorded_treatment="expense"),  # 매출원장 거래를 비용으로 읽음 → 거절
        _item(txn_ids=["T2"], expected_treatment=None),  # 기대 처리 없음 → 거절
    ]}
    findings, errors = check_judgment(raw, u, terms)
    assert [f.status for f in findings] == ["ok", "insufficient", "issue"] and len(errors) == 2
    assert "개별 판매가격" in findings[1].missing_item and findings[1].calc is None
    assert findings[2].values["expected_treatment"] == "asset" and findings[2].summary.startswith("기대 처리 자산")


def test_classification_without_term_needs_evidence():
    u = unit([txn("T1", 1, date(2026, 1, 1))])
    raw = {"findings": [_item(term_ids=[]), _item(term_ids=[], evidence_files=["e.pdf"])]}
    findings, errors = check_judgment(raw, u, [])
    assert len(findings) == 1 and findings[0].documents == ["e.pdf"] and len(errors) == 1


def test_agent_cutoff_date_may_be_a_month_end_within_a_known_period():
    t1 = txn("T1", 1, date(2026, 6, 30), ledger="AP")
    terms = [term(1, "recognition", trigger="other"),
             term(2, "period", period_from=date(2026, 1, 1), period_to=date(2026, 12, 31))]
    month_end = _item(assertion="cutoff", term_ids=["c.pdf#1"], values=[{"name": "condition_date",
                                                                        "value": "2026-06-30"}])
    mid_month = _item(assertion="cutoff", term_ids=["c.pdf#1"], values=[{"name": "condition_date",
                                                                        "value": "2026-06-15"}])
    findings, errors = check_judgment({"findings": [month_end, mid_month]}, unit([t1]), terms, None, {}, CLOSING)
    assert [f.status for f in findings] == ["ok"] and len(errors) == 1


def test_progress_contract_compares_recorded_amount_with_progress():
    from atech_review.contract_review.checks import contract_amount

    t1 = txn("T1", 800, date(2026, 12, 20))
    terms = [term(1, "recognition", trigger="progress"), term(2, "consideration", amount=1_000)]
    report = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("progress", date(2026, 12, 31), progress_rate=0.6)])}
    total = contract_amount(terms)
    found = check_cutoff(unit([t1]), terms[:1], report, CLOSING, total)
    assert found[0].status == "issue" and found[0].values["progress_rate"] == 0.6 and total == 1_000
    assert check_cutoff(unit([txn("T1", 500, date(2026, 12, 20))]), terms[:1], report, CLOSING,
                        total)[0].status == "ok"
    assert check_cutoff(unit([t1]), terms[:1], {}, CLOSING, total)[0].status == "insufficient"


def test_unfinished_progress_report_after_closing_means_condition_not_met():
    t1 = txn("T1", 1, date(2026, 12, 28))
    report = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("progress", date(2027, 1, 5))])}
    found = check_cutoff(unit([t1]), [term(1, "recognition", trigger="acceptance")], report, CLOSING)
    assert found[0].status == "issue"
    before = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("progress", date(2026, 12, 20))])}
    found = check_cutoff(unit([t1]), [term(1, "recognition", trigger="acceptance")], before, CLOSING)
    assert found[0].status == "insufficient" and "진행 보고" in found[0].summary


def test_period_confirmation_satisfies_completion_condition():
    """작업 완료 조건이면, 기간 동안 제공을 마쳤다는 확인이 그 기간 끝의 완료다 (검수 조건에는 쓰지 않는다)."""
    t1 = txn("T1", 10, date(2026, 3, 31))
    rows = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("service_period", date(2026, 3, 31), amount=10, period_from=date(2026, 3, 1),
              period_to=date(2026, 3, 31)),
        event("service_period", date(2026, 4, 30), amount=10, period_from=date(2026, 4, 1),
              period_to=date(2026, 4, 30))])}
    assert check_cutoff(unit([t1]), [term(1, "recognition", trigger="completion")], rows,
                        CLOSING)[0].status == "ok"
    assert check_cutoff(unit([t1]), [term(1, "recognition", trigger="acceptance")], rows,
                        CLOSING)[0].status == "insufficient"


def test_month_rows_and_period_events_without_dates_are_kept():
    pages = {1: "2026년 연간 운영 실적 확인서 (발행 부서: 운영지원팀)\n제공월 상태 금액\n"
                "3월 당월 전부 제공 10\n4월 당월 전부 제공 10"}
    raw = {"terms": [], "events": [{"event": "service_period", "date": "2026-03-15", "amount": 10, "quantity": None,
                                    "description": None, "period_from": "2026-03-01", "period_to": "2026-03-31",
                                    "progress_rate": None, "quote": "3월 당월 전부 제공 10", "page": 1}]}
    r = verify_reading(raw, pages, "e.pdf")
    assert [(e.date, e.period_from) for e in r.events] == [(date(2026, 3, 31), date(2026, 3, 1))]
    raw["events"][0]["quote"] = "당월 전부 제공 10"  # 행에 월이 없으면 기간을 확인할 수 없다
    assert not verify_reading(raw, pages, "e.pdf").events


def test_accuracy_accepts_vat_inclusive_total_and_tolerance():
    t1 = txn("T1", 1_000, date(2026, 6, 1))
    assert check_accuracy(unit([t1]), {"e.pdf": {1: "합계 1,100원"}}, {}, [])[0].status == "ok"
    near = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("delivery", date(2026, 6, 1), amount=1_004)])}
    assert check_accuracy(unit([t1]), {"e.pdf": {1: "x"}}, near, [], tolerance=10)[0].status == "ok"
    assert check_accuracy(unit([t1]), {"e.pdf": {1: "x"}}, near, [])[0].status == "issue"


def test_accuracy_uses_single_contract_amount_for_one_off_contract():
    terms = [term(1, "consideration", amount=1_000)]
    one = check_accuracy(unit([txn("T1", 1_000, date(2026, 6, 1))]), {"e.pdf": {1: "x"}}, {}, terms)
    assert one[0].status == "ok" and "계약 금액" in one[0].summary
    two = unit([txn("T1", 1_000, date(2026, 6, 1)), txn("T2", 1_000, date(2026, 7, 1))])
    assert {f.status for f in check_accuracy(two, {"e.pdf": {1: "x"}}, {}, terms)} == {"insufficient"}


def test_valuation_status_is_decided_by_code_and_needs_evidence():
    from atech_review.contract_review.judge import allowed_assertions, valuation_facts

    t1 = txn("T1", 1_000, date(2026, 6, 1))
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("delivery", date(2026, 6, 1)), event("other", date(2026, 12, 15), description="회수 지연")])}
    assert len(valuation_facts(unit([t1]), readings)) == 1
    assert "valuation" in allowed_assertions([])  # 평가 대상 사실이 없어도 평가를 묻는다
    base = _item(assertion="valuation", term_ids=[], expected_treatment=None, recorded_treatment=None,
                 evidence_files=["e.pdf"])
    raw = {"findings": [base | {"adjustment_required": True}, base | {"adjustment_required": False},
                        base | {"adjustment_required": True, "evidence_files": []},
                        base | {"adjustment_required": None}]}
    findings, errors = check_judgment(raw, unit([t1]), [], {"valuation"}, readings, CLOSING)
    assert [f.status for f in findings] == ["issue", "ok"] and len(errors) == 2
    assert findings[0].values["adjustment_required"] is True and findings[0].summary.startswith("충당·감액 반영")


def test_total_misread_as_unit_price_is_not_compared():
    t1 = txn("T1", 3_000, date(2026, 6, 1), quantity=10).model_copy(update={"unit_price": 300})
    total_as_price = term(1, "consideration", consideration="unit_price", amount=3_000)
    found = check_accuracy(unit([t1]), {"e.pdf": {1: "x"}}, {}, [total_as_price])
    assert all(f.summary.find("단가") == -1 or f.status != "issue" for f in found)


def test_service_period_condition_uses_dated_provision_events():
    t1, t2 = txn("T1", 1, date(2026, 6, 10), ledger="AP"), txn("T2", 1, date(2026, 12, 30), ledger="AP")
    rows = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("completion", date(2026, 6, 9), amount=1), event("completion", date(2027, 1, 3), amount=1)])}
    found = check_cutoff(unit([t1, t2]), [term(1, "recognition", trigger="service_period")], rows, CLOSING)
    assert [(f.txn_ids[0], f.status) for f in found] == [("T1", "ok"), ("T2", "issue")]


def test_term_review_adds_only_missing_terms(tmp_path, monkeypatch):
    """조건이 있는 문서만 한 번 더 읽어, 빠진 조건만 더한다 (원문 대조는 그대로)."""
    from atech_review.contract_review import reading
    from atech_review.evidence_schema import DocumentPage, DocumentRecord

    page = "제1조 수령 시 소유권이 이전된다. 제2조 반환보증금을 예치한다."
    monkeypatch.setattr(reading, "read_pdf", lambda p: DocumentRecord(
        document_id="c.pdf", file_name="c.pdf", pages=[DocumentPage(page=1, text=page)]))
    pdf = tmp_path / "c.pdf"
    pdf.write_bytes(b"x")
    blank = {"trigger": None, "consideration": None, "right": None, "amount": None, "rate": None, "base": None,
             "period_from": None, "period_to": None, "page": 1}
    first = blank | {"category": "recognition", "summary": "수령", "trigger": "delivery",
                     "quote": "수령 시 소유권이 이전된다"}
    missing = blank | {"category": "right_obligation", "summary": "보증금", "right": "deposit",
                       "quote": "반환보증금을 예치한다"}
    calls = []

    def fake(instructions, prompt, schema, name):
        calls.append(name)
        return ({"terms": [first], "events": []} if name == "document_reading"
                else {"terms": [first, missing], "events": []}), 0.001

    cfg = CFG | {"term_review": True}
    r, _, usd = reading.read_document(pdf, cfg, fake, tmp_path / "cache")
    assert [t.right for t in r.terms] == [None, "deposit"] and calls == ["document_reading", "term_review"]
    assert usd == pytest.approx(0.002)
    r2, _, usd2 = reading.read_document(pdf, cfg, fake, tmp_path / "cache")  # 두 번째는 캐시
    assert len(r2.terms) == 2 and usd2 == 0 and len(calls) == 2


def test_split_counts_only_for_revenue():
    u = unit([txn("T1", 1, date(2026, 1, 1), ledger="AP")])
    raw = {"findings": [_item(expected_treatment="expense", recorded_treatment="expense", split_required=True)]}
    findings, _ = check_judgment(raw, u, [term(1, "right_obligation", right="lease")])
    assert findings[0].status == "ok" and findings[0].values["split_required"] is False


def test_judge_uses_short_term_ids():
    from atech_review.contract_review.judge import judge_prompt

    u = unit([txn("T1", 1, date(2026, 1, 1))])
    terms = [term(1, "right_obligation", right="consignment")]
    assert '"term_id": "t1"' in judge_prompt(u, terms, terms, {}, [], [])
    findings, errors = check_judgment({"findings": [_item(term_ids=["t1"])]}, u, terms)
    assert not errors and findings[0].term_ids == ["c.pdf#1"]


# ── 계산 노드에 넘기는 형식 ───────────────────────────────────────────
def test_prorate_finding_carries_full_period_after_part_and_period_price():
    """남은 기간만 적힌 증빙이어도 전체 기간은 거래일을 덮는 계약 조건에서, 기간 단가는 단가 × 개월 = 금액에서."""
    terms = [term(1, "recognition", trigger="service_period", period_from=date(2026, 10, 1),
                  period_to=date(2027, 9, 30)),
             term(2, "consideration", amount=1_200), term(3, "consideration", amount=100)]
    remaining = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event(
        "service_period", date(2027, 9, 30), period_from=date(2027, 1, 1), period_to=date(2027, 9, 30))])}
    f = check_cutoff(unit([txn("T1", 1_200, date(2026, 10, 1), ledger="AP")]), terms[:1], remaining, CLOSING,
                     all_terms=terms)[0]
    assert f.status == "issue" and f.calc == "prorate"
    assert (f.values["period_from"], f.values["period_to"]) == ("2026-10-01", "2027-09-30")
    assert (f.values["after_from"], f.values["after_to"]) == ("2027-01-01", "2027-09-30")
    assert (f.values["period_price"], f.values["period_unit"]) == (100, "month")
    assert f.sources["period_from"] == "c.pdf#1" and f.sources["period_price"] == "c.pdf#3"
    assert f.sources["after_from"] == "e.pdf"


def test_prorate_without_covering_term_uses_evidence_period():
    crossing = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event(
        "service_period", date(2026, 12, 1), period_from=date(2026, 12, 1), period_to=date(2027, 11, 30))])}
    f = check_cutoff(unit([txn("T1", 1_200, date(2026, 12, 1), ledger="AP")]),
                     [term(1, "recognition", trigger="service_period")], crossing, CLOSING)[0]
    assert f.values["period_from"] == "2026-12-01" and f.sources["period_from"] == "e.pdf"
    assert "period_price" not in f.values  # 단가 조건이 없으면 적지 않는다


def test_issue_findings_always_carry_calc_kind():
    from atech_review.contract_review_schema import Finding

    t1 = txn("T1", 1_000, date(2026, 12, 29))
    late = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("acceptance", date(2027, 1, 4))])}
    f = check_cutoff(unit([t1]), [term(1, "recognition", trigger="acceptance")], late, CLOSING)[0]
    assert f.calc == "full" and f.sources["condition_date"] == "e.pdf"
    limit = term(2, "consideration", consideration="limit", amount=500)
    f = check_consideration(unit([t1]), [limit])[0]
    assert f.calc == "limit_excess" and f.sources["limit"] == "c.pdf#2"
    with pytest.raises(ValueError):  # 오류 의심에 계산 종류가 없으면 거절
        Finding(assertion="cutoff", status="issue", txn_ids=["T1"], summary="s", decided_by="code")
    with pytest.raises(ValueError):  # 적정에는 계산 종류를 두지 않는다
        Finding(assertion="cutoff", status="ok", txn_ids=["T1"], summary="s", decided_by="code", calc="full")


def test_agent_values_are_typed_and_money_must_be_in_source():
    t1 = txn("T1", 1_000, date(2026, 6, 1))
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("other", date(2026, 12, 15))])}
    pages = {"e.pdf": {1: "배분 회수액 450원 확정"}}
    base = _item(assertion="valuation", term_ids=[], expected_treatment=None, recorded_treatment=None,
                 evidence_files=["e.pdf"], adjustment_required=True)
    raw = {"findings": [base | {"values": [{"name": "expected_recovery", "value": "450원"}]},
                        base | {"values": [{"name": "expected_recovery", "value": "999"}]}]}
    findings, errors = check_judgment(raw, unit([t1]), [], {"valuation"}, readings, CLOSING, pages)
    assert not errors and findings[0].calc == "allowance"
    assert findings[0].values["expected_recovery"] == 450 and findings[0].values["adjustment_required"] is True
    assert findings[0].values["receivable_amount"] == 1_000
    assert "expected_recovery" not in findings[1].values  # 원문에 없는 금액은 버린다


def test_split_keeps_only_priced_consideration_terms():
    u = unit([txn("T1", 1_000, date(2026, 6, 1))])
    terms = [term(1, "right_obligation", right="multiple_obligations"),
             term(2, "consideration", amount=700), term(3, "consideration"), term(4, "consideration", amount=300)]
    raw = {"findings": [_item(term_ids=["t1"], expected_treatment="revenue", recorded_treatment="revenue",
                              split_required=True, price_term_ids=["t2", "t3", "t4"])]}
    f = check_judgment(raw, u, terms)[0][0]
    assert f.calc == "allocate" and f.price_term_ids == ["c.pdf#2", "c.pdf#4"] and "c.pdf#2" in f.term_ids
    assert f.values["split_required"] is True
    raw = {"findings": [_item(term_ids=["t1"], price_term_ids=["t2"])]}  # 재분류에는 배분 가격을 두지 않는다
    f = check_judgment(raw, u, terms)[0][0]
    assert f.calc == "reclassify" and f.price_term_ids == []


# ── 재작업: 수행의무 분리·완전성·기간귀속 정리·계산 ────────────────────
def test_split_is_ok_when_every_obligation_is_performed_before_closing():
    u = unit([txn("T1", 1_000, date(2026, 6, 1))])
    terms = [term(1, "right_obligation", right="multiple_obligations")]
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[event("delivery", date(2026, 6, 1)),
                                                                     event("completion", date(2026, 6, 20))])}
    raw = {"findings": [_item(term_ids=["t1"], expected_treatment="revenue", recorded_treatment="revenue",
                              split_required=True)]}
    assert check_judgment(raw, u, terms, readings=readings, closing=CLOSING)[0][0].status == "ok"
    later = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("service_period", date(2027, 5, 31), period_from=date(2026, 6, 1), period_to=date(2027, 5, 31))])}
    f = check_judgment(raw, u, terms, readings=later, closing=CLOSING)[0][0]
    assert f.status == "insufficient"  # 결산일 후까지 이행이 남았는데 의무별 가격이 없음


def test_unrecorded_performance_needs_the_amount_in_source():
    u = unit([txn("T1", 1_000, date(2026, 6, 1))])
    pages = {"e.pdf": {1: "12월 작업분 500,000원 미청구"}, "c.pdf": {1: ""}}
    base = _item(assertion="completeness", term_ids=[], evidence_files=["e.pdf"], expected_treatment=None,
                 recorded_treatment=None)
    raw = {"findings": [base | {"values": [{"name": "unrecorded_amount", "value": "500000"}]},
                        base | {"values": [{"name": "unrecorded_amount", "value": "900000"}]}]}
    findings, errors = check_judgment(raw, u, [], {"completeness"}, pages=pages)
    assert [(f.status, f.calc) for f in findings] == [("issue", "unrecorded"), ("ok", None)] and not errors
    assert findings[0].values == {"unrecorded_amount": 500_000} and findings[0].sources["unrecorded_amount"] == "e.pdf"


def test_unrecorded_is_dropped_when_the_ledger_has_it_elsewhere():
    from atech_review.contract_review.run import verify_unrecorded
    from atech_review.contract_review_schema import Finding

    u = unit([txn("T1", 1_000, date(2026, 6, 1))])
    f = Finding(assertion="completeness", status="issue", txn_ids=["T1"], decided_by="agent", summary="s",
                calc="unrecorded", values={"unrecorded_amount": 500_000})
    elsewhere = txn("T7", 500_000, date(2026, 4, 1))
    assert verify_unrecorded(u, [f], [u.txns[0]], 0.1)[0].status == "issue"
    assert verify_unrecorded(u, [f], [u.txns[0], elsewhere], 0.1)[0].status == "ok"
    # 매월 같은 금액: 맞지 않은 행(12월)의 시기에 원장 거래가 없으면 다른 달 거래가 있어도 미계상
    monthly = unit([txn("T1", 500_000, date(2026, 11, 30))])
    monthly.own_files = ["e.pdf"]
    readings = {"e.pdf": DocumentReading(file_name="e.pdf", events=[
        event("service_period", date(2026, 11, 30), amount=500_000, period_from=date(2026, 11, 1),
              period_to=date(2026, 11, 30)),
        event("service_period", date(2026, 12, 31), amount=500_000, period_from=date(2026, 12, 1),
              period_to=date(2026, 12, 31))])}
    assert verify_unrecorded(monthly, [f], monthly.txns, 0.1, readings)[0].status == "issue"
    assert verify_unrecorded(monthly, [f], [*monthly.txns, txn("T8", 500_000, date(2027, 1, 15))], 0.1,
                             readings)[0].status == "ok"


def test_treatment_must_fit_the_ledger():
    u = unit([txn("T1", 1, date(2026, 1, 1))])
    raw = {"findings": [_item(expected_treatment="expense", recorded_treatment="revenue")]}
    findings, errors = check_judgment(raw, u, [term(1, "right_obligation", right="other")])
    assert not findings and "맞지 않음" in errors[0]


def test_settle_cutoff_code_first_and_window():
    from atech_review.contract_review.run import settle_cutoff
    from atech_review.contract_review_schema import Finding

    near, far = txn("T1", 1, date(2026, 12, 20)), txn("T2", 1, date(2026, 3, 1))
    u = unit([near, far])
    code = [Finding(assertion="cutoff", status="ok", txn_ids=["T1"], decided_by="code", summary="s")]
    agent = [Finding(assertion="cutoff", status="issue", txn_ids=["T1"], decided_by="agent", summary="s", calc="full")]
    out = settle_cutoff(u, code, agent, {}, CLOSING, 31)
    assert [(f.status, f.txn_ids, f.decided_by) for f in out] == [("ok", ["T1"], "code"), ("ok", ["T2"], "code")]
    out = settle_cutoff(u, [], [], {}, CLOSING, 31)  # 판정이 없으면 결산일 근처 거래만 자료 부족
    assert [(f.status, f.txn_ids) for f in out] == [("insufficient", ["T1"]), ("ok", ["T2"])]


def test_calculation_and_pending():
    from atech_review.contract_review.calc import calculate
    from atech_review.contract_review_schema import BundleReview, Finding

    t1 = txn("T1", 1_200, date(2026, 12, 1))
    period = term(1, "period", period_from=date(2026, 12, 1), period_to=date(2027, 11, 30))
    prorate = Finding(assertion="cutoff", status="issue", txn_ids=["T1"], decided_by="code", summary="s",
                      calc="prorate", values={"period_from": "2026-12-01", "period_to": "2027-11-30"},
                      sources={"period_from": "c.pdf#1", "period_to": "c.pdf#1"})
    held = Finding(assertion="valuation", status="issue", txn_ids=["T1"], decided_by="agent", summary="s",
                   calc="allowance", values={"adjustment_required": True})
    r = BundleReview(review_id="계약 K-1", counterparty_names=[PARTY], txn_ids=["T1"], terms=[period],
                     findings=[prorate, held])
    done, pending = calculate([r], [], [t1], CLOSING)
    assert (done.status, done.amount, done.formula) == ("done", 1_100, "1,200 × 11개월 ÷ 12개월")
    assert done.steps[-1].operation == "multiply" and done.steps[-1].final
    assert pending.status == "pending" and pending.amount is None and pending.missing_item
