"""계산·판정·인계 경계 검증. 실제 데이터셋의 이름·번호·정답은 사용하지 않는다."""
from types import SimpleNamespace

import pytest

from atech_review.contract_review.agent import _adjustment, check_answer, run_calc
from atech_review.contract_review_schema import Quote
from atech_review.graph.handoff import _Refs, _calculation
from atech_review.web.adapter import case_dto
from changhoon_review.controls import _calculation_expected
from test_bundle_agent import _answer, _finding, calc, estimate_session, session, step


@pytest.mark.parametrize("scale", [1, 7, 13])
def test_compound_allocation_and_period_export_independently_recomputes(scale):
    s = session()
    s.pages["new.pdf"] = {1: f"배분 {1200000*scale:,}원 독립판매가격 300,000원 900,000원. "
                           "기간 2026-12-01 ~ 2027-11-30"}
    recipe = calc("steps", steps=[step("source_value", a=str(1200000*scale)),
                                  step("add", factors=["300000", "900000"]),
                                  step("allocate", factors=["#1", "300000", "#2"]),
                                  step("prorate", amount="#3", period_from="2026-12-01", period_to="2027-11-30")])
    computations = run_calc(s, recipe)
    checked = SimpleNamespace(finding=_finding_model(), calcs=computations, amount_error=None)
    adjustment = _adjustment(s.unit, checked, 1)
    assert adjustment.amount == 275000*scale
    bundle = _calculation([adjustment], {"T1", "T2", "T3"})
    assert bundle.status == "Completed" and all(r.status == "Completed" for r in bundle.results)
    package = SimpleNamespace(case=SimpleNamespace(transactions=s.unit.txns), calculation=bundle)
    for result in bundle.results:
        expected, _ = _calculation_expected(result, package)
        assert expected == result.result
    altered = bundle.results[-1].model_copy(update={"inputs": {"factors": ["300000", "0.5"]}})
    if scale == 1:
        assert _calculation_expected(altered, package)[0] != altered.result
    else:
        with pytest.raises(ValueError, match="선행 결과"):
            _calculation_expected(altered, package)


def _finding_model():
    from atech_review.contract_review_schema import Finding
    return Finding(assertion="classification", status="issue", txn_ids=["T1"], summary="분류 검토")


@pytest.mark.parametrize("recipe", [
    calc("source_amount", source_amount="1200000"),
    calc("present_value", payment="10000000", rate="0.04", periods="3", timing="end", booked="20000000"),
    calc("effective_interest", start_amount="50000000", end_amount="53000000", periods="6", elapsed="1"),
    calc("lower_of_cost_nrv", quantity="50", unit_cost="40000", unit_price="35000", unit_selling_cost="2000"),
    calc("expected_value", quantity="40", outcomes=[{"probability":"0.6","amount":"0"},
        {"probability":"0.3","amount":"100000"}, {"probability":"0.1","amount":"300000"}]),
    calc("recoverable_shortfall", balance="9000000", recoverable="3000000", booked="1000000"),
])
def test_estimates_and_booked_deduction_survive_handoff(recipe):
    s = estimate_session()
    adjustment = _adjustment(s.unit, SimpleNamespace(finding=_finding_model(), calcs=run_calc(s, recipe), amount_error=None), 1)
    bundle = _calculation([adjustment], {"T1", "T2", "T3"})
    assert bundle.status == "Completed"
    package = SimpleNamespace(case=SimpleNamespace(transactions=s.unit.txns), calculation=bundle)
    assert bundle.results[-1].result == adjustment.amount
    for result in bundle.results:
        assert _calculation_expected(result, package)[0] == result.result


def test_missing_condition_and_wrong_recorded_account_cannot_pass_as_error():
    s = session()
    for changes in [{"condition_assessment":"unknown"}, {"recorded_basis":"ledger", "recorded_account":"존재하지 않는 계정"}]:
        out, errors, _ = check_answer(s, _answer(_finding(**changes)), last=False)
        assert not out and errors
        out, _, _ = check_answer(s, _answer(_finding(**changes)), last=True)
        assert not out[0].calcs
        if changes.get("condition_assessment") == "unknown":
            assert out[0].finding.status == "insufficient" and out[0].finding.missing_item
        else:
            assert out[0].amount_error
    out, errors, _ = check_answer(s, _answer(_finding(status="ok", calc=None)), last=False)
    assert not errors and out[0].finding.status == "ok"


def test_valuation_does_not_mistake_original_balance_for_allowance():
    claim = _finding(assertion="valuation", ledger_check={"ledger":"AR"})
    out, errors, _ = check_answer(session(), _answer(claim), last=False)
    assert not errors and out[0].calcs
    assert check_answer(session(), _answer(claim | {"assertion":"completeness"}), last=False)[1]


def test_handoff_keeps_zero_and_adjacent_account_in_one_quote():
    page = "회사Z / 연구개발비 / 자산0\n20,000,000"
    refs = _Refs("case", lambda f, p: page)
    refs.add(Quote(file_name="source.pdf", page=1, text="회사Z / 연구개발비 / 자산0 / 20,000,000"), "기장 상태")
    assert len(refs.items) == 1 and refs.items[0].quote == page


@pytest.mark.parametrize("proof,valid", [("T1 / 외상매출금 / 상품매출 600,000", True),
                                       ("T2 / 외상매출금 / 상품매출 600,000", False),
                                       ("T10 / 외상매출금 / 상품매출 600,000", False),
                                       ("T1 / 외상매출금 / 상품매출채권 600,000", False),
                                       ("T1 / 미지급금 / 수선비 600,000", False)])
def test_subledger_account_can_be_supported_by_same_voucher_journal(proof, valid):
    s = session()
    s.seen["T1"] = s.seen["T1"].model_copy(update={"account_name":"외상매출금"})
    s.pages["journal.pdf"] = {1:proof}
    claim = _finding(assertion="cutoff", txn_ids=["T1"], recorded_basis="ledger", recorded_account="상품매출",
                     ledger_check=None, calc=calc("full", txn_ids=["T1"]),
                     quotes=[{"file":"journal.pdf", "page":1, "text":proof}])
    out, errors, _ = check_answer(s, _answer(claim), last=False)
    assert bool(out) == valid and bool(errors) != valid


def test_same_assertion_can_have_separate_journal_adjustments():
    from atech_review.contract_review_schema import Adjustment, BundleReview, ContractReviewResult, Finding, Step
    from atech_review.graph.handoff import route
    s = session()
    findings = [Finding(assertion="cutoff", status="issue", txn_ids=["T1"], summary="수익 취소", finding_id="F1"),
                Finding(assertion="cutoff", status="issue", txn_ids=["T1"], summary="원가 복구", finding_id="F2")]
    adjs = [Adjustment(calc_id=f"A{k}", review_id=s.unit.review_id, assertion="cutoff", txn_ids=["T1"],
                       finding_id=f"F{k}", status="done", amount=amount,
                       steps=[Step(name="금액", operation="source_value", inputs={"a":amount}, result=amount, final=True)])
            for k, amount in [(1,600000),(2,360000)]]
    review = ContractReviewResult(reviews=[BundleReview(review_id=s.unit.review_id, counterparty_names=["상대"],
                                                       txn_ids=["T1"], findings=findings)], adjustments=adjs)
    routed = route(s.unit.txns, review, s.closing, lambda f,p: None)
    package = routed.packages[0]
    assert [r.result for r in package.calculation.results] == [600000,360000]


@pytest.mark.parametrize("disposition,state,amount", [("Pass","WaitingHuman",250), ("Rework","Rework",None)])
def test_ui_respects_control_gate_and_allowed_actions(disposition, state, amount):
    package = {"case":{"transactions":[], "perspective":"검토", "selection_reason":"검증", "facts":{}},
               "evidence_review":{"references":[], "status":"Sufficient"},
               "calculation":{"status":"Completed", "results":[{"status":"Completed", "result":250, "explanation":"수정 금액"}]}}
    agent = {"processing_state":state, "control_review":{"disposition":disposition},
             "allowed_actions":["CreateRequest"] if state == "Rework" else ["Approve","Reject"]}
    dto = case_dto({"id":"case", "package":package, "agent":agent}, {}, {"run_id":"run"}, [], {}, True)
    assert dto["adjustment_amount_krw"] == amount
    assert dto["provisional_adjustment_amount_krw"] == 250
    assert dto["processing_state"] == state
    if state == "Rework":
        assert dto["allowed_actions"] == ["CreateRequest"]


def test_ui_primary_final_amount_does_not_depend_on_finding_order():
    from atech_review.web.adapter import _primary
    entries = [{"status":"Completed", "result":amount, "explanation":"수정 금액"} for amount in [600000,360000]]
    assert _primary(entries)["result"] == _primary(entries[::-1])["result"] == 600000


def test_normal_auto_closed_case_does_not_keep_screening_amount_as_adjustment():
    package = {"case":{"transactions":[],"perspective":"분류","selection_reason":"검증","facts":{}},
               "evidence_review":{"references":[],"status":"Sufficient"},
               "calculation":{"status":"Completed","results":[{"status":"Completed","result":370,
                               "explanation":"수정 금액"}]}}
    dto = case_dto({"id":"case","queued":False,"package":package,
                    "agent":{"accounting_review":{"status":"Closed"},"processing_state":"Completed",
                             "control_review":{"disposition":"Pass"},"allowed_actions":[]}},
                   {}, {"run_id":"run"}, [], {}, True)
    assert dto["status"] == "Closed" and dto["adjustment_amount_krw"] is None
    assert dto["provisional_adjustment_amount_krw"] == 370
    assert dto["issue"] == "정상 종결" and dto["screening_issue"] == "분류"


def test_missing_posting_is_anchored_to_contract_without_inventing_voucher():
    s = session()
    out, errors, _ = check_answer(s, _answer(_finding(txn_ids=[])), last=False)
    assert not errors and out[0].finding.scope == "contract"
    assert out[0].finding.txn_ids == [t.txn_id for t in s.unit.txns]
    s.unit.contract_no = None
    assert check_answer(s, _answer(_finding(txn_ids=[])), last=False)[1]
    assert check_answer(session(), _answer(_finding(txn_ids=[], assertion="occurrence")), last=False)[1]


def test_full_journal_amount_cannot_be_replaced_by_secondary_measurement():
    s = session()
    claim = _finding(assertion="classification", txn_ids=["T1"], ledger_check=None,
                     entry_scope="entire_selected_ledger_amount", calc=calc("steps", steps=[
                         step("sum_transactions", txn_ids=["T1"]),
                         step("multiply", factors=["#1", "0.03"])]))
    assert check_answer(s, _answer(claim), last=False)[1]
    assert not check_answer(s, _answer(claim | {"entry_scope":"partial"}), last=False)[1]


def test_export_does_not_round_large_factors_to_six_significant_digits():
    s = session()
    s.pages["factors.pdf"] = {1:"기준 금액 1,234,567원, 비율 91%"}
    computation = run_calc(s, calc("steps", steps=[step("multiply", factors=["1234567","0.91"])]))
    adjustment = _adjustment(s.unit, SimpleNamespace(finding=_finding_model(), calcs=computation, amount_error=None), 1)
    bundle = _calculation([adjustment], {"T1"})
    package = SimpleNamespace(case=SimpleNamespace(transactions=s.unit.txns), calculation=bundle)
    assert _calculation_expected(bundle.results[0], package)[0] == adjustment.amount == 1123456
