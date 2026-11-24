"""금액식 계보·문제 모으기·시도 기록. 이름·수량·금액은 테스트용으로 지어낸 값이다.

같은 수량을 두 번 곱하거나 기장액을 두 번 빼는 계산은 출처가 모두 확인돼도 받지 않는다.
같은 율을 다시 쓰는 정상 계산(현재가치 뒤 이자 등)은 막지 않는다.
"""
from datetime import date

import pytest
from test_bundle_agent import NO_HIT, _answer, _finding, calc, step, txn, unit

from atech_review.config import load_yaml
from atech_review.contract_review.agent import (
    FinalPremiseFailed,
    Session,
    amount_of,
    check_answer,
    narrative_amounts,
    review_bundle,
    run_calc,
)
from atech_review.contract_review_schema import BundleReview
from atech_review.matching_schema import MatchingResult


def measured(qty, booked, costs=(150_000, 450_000)):
    t = txn("Q1", 3_000_000).model_copy(update={"quantity": qty})
    text = (f"판매 {qty}대. 확률 무수리 0.8·경미 0.15·주요 0.05, 건당 {costs[0]:,}원·{costs[1]:,}원. "
            f"기장 충당부채 {booked:,}원. 할인율 4%")
    u = unit([t])
    u.contract_files, u.evidence_files = ["m.pdf"], []
    s = Session(u, [t], date(2031, 12, 31), {"m.pdf": {1: text}}, seen={"Q1": t})
    outcomes = [{"probability": "0.8", "amount": "0"}, {"probability": "0.15", "amount": str(costs[0])},
                {"probability": "0.05", "amount": str(costs[1])}]
    return s, outcomes


def ev_step(qty, outcomes):
    return step("expected_value", quantity=str(qty), outcomes=outcomes)


@pytest.mark.parametrize("qty,booked", [(40, 900_000), (120, 2_000_000), (7, 100_000)])
def test_quantity_already_in_a_measurement_is_not_multiplied_again(qty, booked):
    s, outcomes = measured(qty, booked)
    need = qty * (0.15 * 150_000 + 0.05 * 450_000)
    ok = run_calc(s, calc("steps", steps=[ev_step(qty, outcomes)], booked=str(booked)))
    assert amount_of(ok) == round(need - booked)
    again = calc("steps", steps=[ev_step(qty, outcomes), step("multiply", factors=["#1", str(qty)])])
    with pytest.raises(ValueError, match="같은 수량을 두 번"):
        run_calc(s, again)
    via = calc("steps", steps=[ev_step(qty, outcomes), step("add", factors=["#1", "0"]),
                               step("multiply", factors=["#2", str(qty)])])
    with pytest.raises(ValueError, match="같은 수량을 두 번"):  # 중간 단계를 거쳐도 계보가 이어진다
        run_calc(s, via)


@pytest.mark.parametrize("qty", [40, 120])
def test_per_unit_then_quantity_and_rate_reuse_remain_valid(qty):
    s, outcomes = measured(qty, 1)
    per_unit = calc("steps", steps=[ev_step(qty, outcomes), step("divide", a="#1", b=str(qty)),
                                    step("multiply", factors=["#2", str(qty)])])
    assert amount_of(run_calc(s, per_unit)) == qty * 45_000
    rate = calc("steps", steps=[ev_step(qty, outcomes), step("multiply", factors=["#1", "0.04"]),
                                step("multiply", factors=["#2", "0.04"])])
    assert amount_of(run_calc(s, rate))  # 율은 계보 검사 대상이 아니다


@pytest.mark.parametrize("qty,booked", [(40, 900_000), (120, 2_000_000)])
def test_booked_amount_is_deducted_once_whichever_path_the_answer_uses(qty, booked):
    s, outcomes = measured(qty, booked)
    need = round(qty * 45_000 - booked)
    both = calc("steps", steps=[ev_step(qty, outcomes), step("subtract", a="#1", b=str(booked))], booked=str(booked))
    in_steps = calc("steps", steps=[ev_step(qty, outcomes), step("subtract", a="#1", b=str(booked))])
    in_field = calc("steps", steps=[ev_step(qty, outcomes)], booked=str(booked))
    assert amount_of(run_calc(s, both)) == amount_of(run_calc(s, in_steps)) == amount_of(run_calc(s, in_field)) == need
    covered = calc("steps", steps=[ev_step(qty, outcomes), step("subtract", a="#1", b=str(qty * 45_000))])
    s.pages["m.pdf"][1] += f" 기장 {qty * 45_000:,}원"
    with pytest.raises(FinalPremiseFailed):  # 기장액을 반영하면 남는 금액이 없다
        run_calc(s, covered | {"booked": str(qty * 45_000)})


def test_all_unsourced_inputs_are_reported_together():
    s, _ = measured(40, 900_000)
    recipe = calc("steps", steps=[step("allocate", factors=["7770001", "3330001", "9990001"])])
    with pytest.raises(ValueError) as caught:
        run_calc(s, recipe)
    message = str(caught.value)
    assert all(f"인수{k}" in message for k in (1, 2, 3)) and message.count("금액식 1단계") == 3


def test_independent_problems_of_one_finding_are_returned_in_one_retry():
    s, _ = measured(40, 900_000)
    claim = _finding(txn_ids=["Q1"], assertion="valuation", treatment_relation="same", expected=None,
                     ledger_check=None, calc=calc("source_amount", source_amount="8880001"),
                     quotes=[{"file": "m.pdf", "page": 1, "text": "기장 충당부채 900,000원"}])
    errors = check_answer(s, _answer(claim, reviewed=["Q1"]), last=False)[1]
    assert len(errors) == 1
    assert all(part in errors[0] for part in ("같거나 차이가 미확정", "expected", "계산:"))


class _Rejected(Exception):
    pass


def test_attempts_record_feedback_and_whether_each_quote_was_found():
    s, _ = measured(40, 900_000)
    bad = _finding(txn_ids=["Q1"], quotes=[{"file": "m.pdf", "page": 1, "text": "원문에 없는 지어낸 문장"}])
    answers = iter([_answer(bad, reviewed=["Q1"]), _answer(reviewed=["Q1"])])
    log = []
    findings, _, human, _, _, calls = review_bundle(
        s.unit, s.ledger, MatchingResult(bundles=[], total_transactions=0), s.closing,
        load_yaml("contract_review.yaml"), lambda *a: (next(answers), 0.0), {"m.pdf": s.pages["m.pdf"]}, [], log)
    assert calls == 2 and not findings and human is None
    assert [a.attempt for a in log] == [1, 2]
    assert log[0].findings[0]["quotes"][0]["found"] is False and any("인용" in f for f in log[0].feedback)
    restored = BundleReview.model_validate({"review_id": "r", "counterparty_names": ["x"], "txn_ids": ["Q1"]})
    assert restored.attempts == []  # 이전 결과(기록 없음)도 그대로 읽는다

    failing = iter([_answer(bad, reviewed=["Q1"])])

    def ask(*args):
        try:
            return next(failing), 0.0
        except StopIteration:
            raise _Rejected("bad request detail") from None

    log = []
    review_bundle(s.unit, s.ledger, MatchingResult(bundles=[], total_transactions=0), s.closing,
                  load_yaml("contract_review.yaml"), ask, {"m.pdf": s.pages["m.pdf"]}, [], log)
    assert log[-1].call_error and "_Rejected" in log[-1].call_error


TABLE = "Shipment record\nLoaded on\n2033-03-14\nExpected arrival\n2033-03-29\nTerms\nAs per separate contract\n출항 시각 08:45"


@pytest.mark.parametrize("quote,expected", [
    ("Loaded on: 2033-03-14; Expected arrival: 2033-03-29", "Loaded on\n2033-03-14\nExpected arrival\n2033-03-29"),
    ("Terms: As per separate contract", "Terms\nAs per separate contract"),
    ("출항 시각 08:45", "출항 시각 08:45"),
])
def test_label_colons_added_by_the_quoter_are_ignored_and_source_text_is_kept(quote, expected):
    from atech_review.contract_review.agent import _quotes
    s, _ = measured(40, 900_000)
    s.pages["b.pdf"] = {1: TABLE}
    got = _quotes(s, [{"file": "b.pdf", "page": 1, "text": quote}])
    assert got and got[0].text == expected  # 이후 검증·근거 연결은 원문 구간으로 한다


@pytest.mark.parametrize("quote", ["Loaded on: 2033-03-15", "Expected arrival: 2033-04-29",
                                   "Terms: As per oral agreement", "출항 시각 0845"])
def test_label_colon_tolerance_does_not_accept_different_words_or_numbers(quote):
    from atech_review.contract_review.agent import _quotes
    s, _ = measured(40, 900_000)
    s.pages["b.pdf"] = {1: TABLE}
    assert not _quotes(s, [{"file": "b.pdf", "page": 1, "text": quote}])


def covered_claim(s, qty, booked, relation="same", steps_calc=False):
    """필요액(수량 × 기대원가)이 기장액과 같은 평가 판정. 설명은 '추가 조정 없음'."""
    outcomes = [{"probability": "0.8", "amount": "0"}, {"probability": "0.15", "amount": "150000"},
                {"probability": "0.05", "amount": "450000"}]
    measure = (calc("steps", steps=[ev_step(qty, outcomes)], booked=str(booked)) if steps_calc else
               calc("expected_value", quantity=str(qty), outcomes=outcomes, booked=str(booked)))
    return _finding(txn_ids=["Q1"], assertion="valuation", ledger_check=None, treatment_relation=relation,
                    recorded_basis="document", recorded_account="충당부채", recorded_accounts=["충당부채"],
                    journal_entry={"debit": "보증비", "credit": "충당부채"}, main_entry=None,
                    expected="기대원가만큼 충당부채", recorded="이미 같은 금액 기장", calc=measure,
                    quotes=[{"file": "m.pdf", "page": 1, "text": s.pages["m.pdf"][1]}])


@pytest.mark.parametrize("qty", [40, 120])
def test_model_and_code_both_finding_no_difference_closes_as_verified_normal(qty):
    booked = qty * 45_000
    s, _ = measured(qty, booked)
    s.pages["m.pdf"][1] = s.pages["m.pdf"][1].replace("기장 충당부채", "Q1 기장 충당부채")
    claim = covered_claim(s, qty, booked)
    assert check_answer(s, _answer(claim, reviewed=["Q1"]), last=False)[1]  # 먼저 다시 묻는다
    out, _, notes = check_answer(s, _answer(claim, reviewed=["Q1"]), last=True)
    assert out[0].finding.status == "ok" and not out[0].calcs and not out[0].amount_error
    assert "코드 확인" in out[0].finding.summary and any("적정으로 종결" in n for n in notes)


@pytest.mark.parametrize("change", ["model_says_different", "intermediate_premise", "other_problem", "unsourced"])
def test_no_difference_closure_does_not_apply_outside_the_narrow_condition(change):
    qty = 40
    booked = qty * 45_000
    s, _ = measured(qty, booked)
    s.pages["m.pdf"][1] = s.pages["m.pdf"][1].replace("기장 충당부채", "Q1 기장 충당부채")
    claim = covered_claim(s, qty, booked, relation="different" if change == "model_says_different" else "same")
    if change == "intermediate_premise":  # 복합 금액식 중간의 비교는 최종 결론이 아니다
        claim["calc"] = calc("steps", steps=[step("source_value", a=str(booked)),
                                             step("check_greater", a="#1", b=str(booked * 2))])
        s.pages["m.pdf"][1] += f" 기준 {booked * 2:,}원"
    if change == "other_problem":  # 원장 계정 열과 다른 계정을 근거 없이 적음
        s.seen["Q1"] = s.seen["Q1"].model_copy(update={"account_name": "원장계정"})
        claim["recorded_accounts"] = ["없는계정"]
    if change == "unsourced":
        claim["calc"]["booked"] = "1234567"
    out, _, _ = check_answer(s, _answer(claim, reviewed=["Q1"]), last=True)
    assert out[0].finding.status == "issue" and out[0].amount_error  # 회계사 확인 유지


@pytest.mark.parametrize("text,amounts", [
    ("원가 1억2,000만원 복구, 매출 2억 1,600만원 취소", {120_000_000, 216_000_000}),
    ("장려금 18백만원 중 6백만원 반영", {18_000_000, 6_000_000}),
    ("추가 19,600,000원, 기간 3개월, 율 5%", {19_600_000}),
])
def test_amounts_written_in_explanations_are_read_in_common_korean_forms(text, amounts):
    assert narrative_amounts(text) == amounts


def test_explanation_amount_that_differs_from_the_code_result_is_flagged():
    s, outcomes = measured(40, 500_000)
    base = dict(txn_ids=["Q1"], assertion="valuation", ledger_check=None, recorded_basis="document",
                recorded_account="충당부채", recorded_accounts=["충당부채"], treatment_relation="different",
                journal_entry={"debit": "보증비", "credit": "충당부채"}, main_entry=None,
                expected="기대원가 1,800,000원", recorded="기장 500,000원",
                calc=calc("expected_value", quantity="40", outcomes=outcomes, booked="500000"),
                quotes=[{"file": "m.pdf", "page": 1, "text": s.pages["m.pdf"][1]}])
    s.pages["m.pdf"][1] = s.pages["m.pdf"][1].replace("기장 충당부채", "Q1 기장 충당부채")
    base["quotes"][0]["text"] = s.pages["m.pdf"][1]
    right = check_answer(s, _answer(_finding(**base, summary="추가 1,300,000원"), reviewed=["Q1"]), last=False)[0]
    wrong = check_answer(s, _answer(_finding(**base, summary="추가 2,000,000원"), reviewed=["Q1"]), last=False)[0]
    assert "검증되지 않음" not in right[0].finding.summary
    assert "코드 계산 금액 1,300,000원" in wrong[0].finding.summary


def unlabeled(amount=730_000, cost=410_000):
    """계정 열이 없는 원장의 판매 행과, 원가가 적힌 별도 문서."""
    t = txn("U1", amount)
    u = unit([t])
    u.contract_files, u.evidence_files = ["k.pdf"], []
    text = f"U1 인도 후 고객 인수 전. 대응 원가 {cost:,}원은 별도 장부에 기록"
    return Session(u, [t], date(2031, 12, 31), {"k.pdf": {1: text}}, seen={"U1": t}), text


def reversal(text, **kw):
    return _finding(txn_ids=["U1"], assertion="cutoff", ledger_check=None, treatment_relation="different",
                    recorded_basis=None, recorded_account=None, recorded_accounts=["수익계정"], main_entry=None,
                    journal_entry={"debit": "수익계정", "credit": "선수계정"}, expected="이연", recorded="수익 인식",
                    calc=calc("full", txn_ids=["U1"]), quotes=[{"file": "k.pdf", "page": 1, "text": text}]) | kw


@pytest.mark.parametrize("amount", [730_000, 5_120_000])
def test_ledger_without_account_column_proves_the_booked_amount_with_an_unverified_name(amount):
    s, text = unlabeled(amount)
    out, errors, _ = check_answer(s, _answer(reversal(text), reviewed=["U1"]), last=False)
    assert not errors and amount_of(out[0].calcs) == amount
    assert [(b.account, b.basis) for b in out[0].finding.account_bases] == [("수익계정", "ledger_role")]


@pytest.mark.parametrize("cost", [410_000, 2_090_000])
def test_ledger_role_does_not_prove_an_entry_whose_amount_is_not_the_ledger_amount(cost):
    s, text = unlabeled(cost=cost)
    claim = reversal(text, recorded_accounts=["원가계정"], journal_entry={"debit": "재고계정", "credit": "원가계정"},
                     calc=calc("source_amount", source_amount=str(cost)))
    errors = check_answer(s, _answer(claim, reviewed=["U1"]), last=False)[1]
    assert errors and "원장 금액에서 나오지 않음" in errors[0]
    out, _, _ = check_answer(s, _answer(claim, reviewed=["U1"]), last=True)
    assert out[0].amount_error and not out[0].calcs  # 근거가 없으면 그 분개만 회계사 확인


def test_ledger_with_account_column_still_requires_matching_or_cited_account():
    s, text = unlabeled()
    s.seen["U1"] = s.seen["U1"].model_copy(update={"account_name": "원장수익"})
    assert check_answer(s, _answer(reversal(text), reviewed=["U1"]), last=False)[1]



SHARED = ("월별 마감 확인\n거래처가 / 보증\n기장 충당부채\n3,300,000\n거래처A / 보증\n기장 충당부채\n1,100,000\n"
          "판매집단 확률 0.15·0.05, 건당 150,000원·450,000원")


def shared_session():
    s, _ = measured(40, 1_100_000)
    s.pages["close.pdf"] = {1: SHARED}
    s.shared_files = {"close.pdf"}
    return s


def booked_claim_with_rows(rows, booked="1100000", quoted=("판매 40대",)):
    outcomes = [{"probability": "0.8", "amount": "0"}, {"probability": "0.15", "amount": "150000"},
                {"probability": "0.05", "amount": "450000"}]
    return _finding(txn_ids=["Q1"], assertion="valuation", ledger_check=None, treatment_relation="different",
                    recorded_basis="document", recorded_account="충당부채", recorded_accounts=["충당부채"],
                    journal_entry={"debit": "보증비", "credit": "충당부채"}, main_entry=None,
                    expected="기대원가", recorded="일부 기장", value_sources=rows,
                    calc=calc("expected_value", quantity="40", outcomes=outcomes, booked=booked),
                    quotes=[{"file": "m.pdf", "page": 1, "text": q} for q in quoted])


def test_value_row_with_the_target_identifier_extends_the_source_scope():
    s = shared_session()
    row = {"value": "1100000", "file": "close.pdf", "page": 1, "text": "거래처A / 보증\n기장 충당부채\n1,100,000"}
    claim = booked_claim_with_rows([row])
    claim["recorded_accounts"] = ["충당부채"]
    s.seen["Q1"] = s.seen["Q1"].model_copy(update={"account_name": "충당부채"})  # 계정 근거는 원장 (이 테스트의 대상 아님)
    claim["quotes"] = [{"file": "m.pdf", "page": 1, "text": s.pages["m.pdf"][1]}]  # 기장액 행은 value_sources로만 준다
    out, errors, _ = check_answer(s, _answer(claim, reviewed=["Q1"]), last=False)
    assert not errors and amount_of(out[0].calcs) == 40 * 45_000 - 1_100_000
    assert any(q.file_name == "close.pdf" for q in out[0].finding.evidence)


@pytest.mark.parametrize("row,reason", [
    ({"value": "3300000", "file": "close.pdf", "page": 1, "text": "기장 충당부채\n3,300,000"}, "거래처·계약번호"),
    ({"value": "3300000", "file": "close.pdf", "page": 1, "text": "거래처A / 보증\n기장 충당부채\n1,100,000"}, "행이 아님"),
    ({"value": "1100000", "file": "close.pdf", "page": 1, "text": "거래처A 충당부채 1,100,000 (지어낸 행)"}, "찾지 못함"),
])
def test_value_row_from_another_target_or_without_the_value_is_rejected(row, reason):
    s = shared_session()
    errors = check_answer(s, _answer(booked_claim_with_rows([row], booked=row["value"]), reviewed=["Q1"]), last=False)[1]
    assert errors and reason in errors[0]


def test_shared_documents_are_those_used_by_more_than_one_review_target():
    from atech_review.contract_review.agent import shared_documents
    from atech_review.matching_schema import ContractBundle as Bundle
    from atech_review.matching_schema import DocumentRef, MatchingResult

    def bundle(no, *files):
        return Bundle(contract_no=no, counterparty_names=["x"],
                      contract_documents=[DocumentRef(file_name=files[0], role="contract")],
                      evidence_documents=[DocumentRef(file_name=f, role="evidence") for f in files[1:]])
    m = MatchingResult(bundles=[bundle("K-1", "k1.pdf", "month.pdf"), bundle("K-2", "k2.pdf", "month.pdf")],
                       common_documents=[DocumentRef(file_name="policy.pdf", role="policy")], total_transactions=0)
    assert shared_documents(m) == {"month.pdf", "policy.pdf"}


def counterparty_session():
    """이 계약(K-1) 거래 2건 + 같은 거래처의 다른 계약 거래(반품 포함) + 다른 거래처·기간 밖 거래."""
    def row(i, amount, d, code="C7", contract="K-1"):
        return txn(i, amount, d).model_copy(update={"counterparty_code": code, "contract_no": contract})
    mine = [row("M1", 300_000, date(2032, 3, 1)), row("M2", 200_000, date(2032, 9, 1))]
    others = [row("O1", 700_000, date(2032, 5, 1), contract="K-9"), row("O2", -50_000, date(2032, 6, 1), contract="K-9"),
              row("X1", 900_000, date(2032, 5, 1), code="C8"), row("O3", 400_000, date(2033, 1, 5), contract="K-9")]
    u = unit(mine)
    u.contract_files, u.evidence_files = ["r.pdf"], []
    text = "연간 장려금: 2032-01-01부터 2032-12-31까지 거래처 전체 순매출이 1,000,000원을 넘으면 2%"
    return Session(u, [*mine, *others], date(2032, 12, 31), {"r.pdf": {1: text}},
                   seen={t.txn_id: t for t in mine}), text


def test_counterparty_total_includes_other_contracts_and_returns_within_the_cited_period():
    from atech_review.contract_review.agent import counterparty_summary
    s, _ = counterparty_session()
    total = run_calc(s, calc("steps", steps=[step("sum_counterparty", period_from="2032-01-01", period_to="2032-12-31"),
                                             step("check_greater", a="#1", b="1000000"),
                                             step("multiply", factors=["#1", "0.02"])]))
    assert total[0].result == 300_000 + 200_000 + 700_000 - 50_000  # 다른 거래처·기간 밖 제외
    assert amount_of(total) == round(1_150_000 * 0.02)
    assert total[0].steps[0].operation == "source_value" and "4건" in total[0].inputs[0].source
    rows = {r["contract_no"]: r for r in counterparty_summary(s)}
    assert rows["K-9"]["negative_sum"] == -50_000 and rows["K-1"]["in_this_unit"] and not rows["K-9"]["in_this_unit"]


@pytest.mark.parametrize("start,end", [("2032-02-01", "2032-12-31"), ("2032-01-01", "2033-01-31")])
def test_counterparty_total_needs_the_period_written_in_the_source(start, end):
    s, _ = counterparty_session()
    with pytest.raises(ValueError, match="원문에 없음"):
        run_calc(s, calc("steps", steps=[step("sum_counterparty", period_from=start, period_to=end)]))


def test_counterparty_total_passes_the_independent_recheck_as_a_sourced_input():
    from types import SimpleNamespace

    from atech_review.contract_review.agent import _adjustment
    from atech_review.graph.handoff import _calculation
    from changhoon_review.controls import _calculation_expected
    s, text = counterparty_session()
    recipe = calc("steps", steps=[step("sum_counterparty", period_from="2032-01-01", period_to="2032-12-31"),
                                  step("multiply", factors=["#1", "0.02"])])
    claim = _finding(txn_ids=["M1", "M2"], calc=recipe, ledger_check=NO_HIT,
                     quotes=[{"file": "r.pdf", "page": 1, "text": text}])
    out, errors, _ = check_answer(s, _answer(claim, reviewed=["M1", "M2"]), last=False)
    assert not errors and amount_of(out[0].calcs) == 23_000
    bundle = _calculation([_adjustment(s.unit, out[0], 1)], {"M1", "M2"})
    package = SimpleNamespace(case=SimpleNamespace(transactions=s.unit.txns), calculation=bundle)
    assert [_calculation_expected(r, package)[0] for r in bundle.results] == [r.result for r in bundle.results]



def test_entries_the_answer_itself_requires_are_asked_for_and_marked_when_still_missing():
    s, text = unlabeled(amount=730_000, cost=410_000)
    plan = [{"debit": "수익계정", "credit": "선수계정"}, {"debit": "재고계정", "credit": "원가계정"}]
    main = reversal(text, required_entries=plan)
    _, errors, _ = check_answer(s, _answer(main, reviewed=["U1"]), last=False)
    assert errors and "재고계정 / 원가계정" in errors[0]
    out, _, notes = check_answer(s, _answer(main, reviewed=["U1"]), last=True)
    assert amount_of(out[0].calcs) == 730_000  # 검증된 주 분개는 그대로 진행
    assert "부수 분개 미산정: 재고계정 / 원가계정" in out[0].finding.summary and any("회계사 확인" in n for n in notes)
    second = reversal(text, journal_entry={"debit": "재고계정", "credit": "원가계정"}, required_entries=plan,
                      recorded_accounts=["원가계정"], calc=calc("source_amount", source_amount="410000"))
    _, errors, _ = check_answer(s, _answer(main, second, reviewed=["U1"]), last=False)
    assert not any("required_entries" in e for e in errors)  # 목록의 분개가 모두 판정으로 나오면 묻지 않는다


def test_shared_value_row_is_accepted_under_the_target_header_and_rejected_under_another():
    from atech_review.contract_review.agent import _value_sources
    s = shared_session()
    row = lambda v, t: {"value": v, "file": "close.pdf", "page": 1, "text": t}  # noqa: E731
    found, problems = _value_sources(s, [row("1100000", "기장 충당부채\n1,100,000")], ["Q1"])
    assert found and not problems  # 행에 식별자가 없어도 바로 위 머리글이 판정 대상(거래처A)
    other = s.ledger[0].model_copy(update={"txn_id": "Q9", "counterparty_name": "거래처나", "contract_no": "K-9"})
    s.ledger = [*s.ledger, other]
    s.pages["close.pdf"] = {1: "거래처A / 보증\n기장 충당부채\n1,100,000\n거래처나 / 보증\n기장 충당부채\n3,300,000"}
    found, problems = _value_sources(s, [row("3300000", "기장 충당부채\n3,300,000")], ["Q1"])
    assert not found and "구간에 있지 않음" in problems[0]  # 가까운 머리글이 다른 거래처


def test_value_source_date_must_be_written_in_the_row():
    from atech_review.contract_review.agent import _value_sources
    s = shared_session()
    s.pages["close.pdf"] = {1: "거래처A / 유지보수\n제공 기간 2026-10-01 ~ 2027-09-30"}
    ok, problems = _value_sources(s, [{"value": "2027-09-30", "file": "close.pdf", "page": 1,
                                       "text": "제공 기간 2026-10-01 ~ 2027-09-30"}], ["Q1"])
    assert ok and not problems
    bad, problems = _value_sources(s, [{"value": "2027-12-31", "file": "close.pdf", "page": 1,
                                        "text": "제공 기간 2026-10-01 ~ 2027-09-30"}], ["Q1"])
    assert not bad and "날짜가 적힌 행이 아님" in problems[0]


def test_company_wide_policy_row_without_any_target_header_is_accepted_only_in_common_documents():
    from atech_review.contract_review.agent import _value_sources
    s = shared_session()
    s.pages["policy.pdf"] = {1: chr(10).join(["회계정책", "매출원가 기록", "거래별 공급가액의 60%를 원가로 설정"])}
    row = {"value": "0.6", "file": "policy.pdf", "page": 1, "text": "거래별 공급가액의 60%를 원가로 설정"}
    s.shared_files = {"close.pdf", "policy.pdf"}
    assert "구간에 있지 않음" in _value_sources(s, [row], ["Q1"])[1][0]  # 공통 문서가 아니면 머리글이 필요
    s.common_files = {"policy.pdf"}
    found, problems = _value_sources(s, [row], ["Q1"])
    assert found and not problems


def test_value_row_naming_only_another_target_is_rejected_even_in_a_common_document():
    from atech_review.contract_review.agent import _value_sources
    s = shared_session()
    other = s.ledger[0].model_copy(update={"txn_id": "Q9", "counterparty_name": "주식회사 거래처나",
                                           "contract_no": "K-9"})
    s.ledger = [*s.ledger, other]
    s.pages["policy.pdf"] = {1: chr(10).join(["회계정책", "선수금",
                                              "거래처나 선급금 순액 1,100,000원은 선수금에 보유"])}
    s.shared_files = s.common_files = {"policy.pdf"}
    row = {"value": "1100000", "file": "policy.pdf", "page": 1,
           "text": "거래처나 선급금 순액 1,100,000원은 선수금에 보유"}
    found, problems = _value_sources(s, [row], ["Q1"])
    assert not found and "구간에 있지 않음" in problems[0]  # 머리글이 없어도 행이 다른 거래처를 가리킨다


@pytest.mark.parametrize("header,ok", [("거래처A의 보증", True), ("거래처나의 보증", False),
                                       ("거래처나는 보증", False)])
def test_header_name_followed_by_a_particle_is_recognised(header, ok):
    from atech_review.contract_review.agent import _value_sources
    s = shared_session()
    other = s.ledger[0].model_copy(update={"txn_id": "Q9", "counterparty_name": "거래처나", "contract_no": "K-9"})
    s.ledger = [*s.ledger, other]
    s.pages["close.pdf"] = {1: chr(10).join([header, "기장 충당부채", "1,100,000"])}
    s.common_files = {"close.pdf"}  # 머리글을 못 알아보면 공통 문서로 통과해 버리는 경우
    found, _ = _value_sources(s, [{"value": "1100000", "file": "close.pdf", "page": 1,
                                   "text": "기장 충당부채\n1,100,000"}], ["Q1"])
    assert bool(found) is ok
