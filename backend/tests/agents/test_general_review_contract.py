"""일반적인 분개·출처·상태 계약. 실제 자료의 이름·사례·정답을 사용하지 않는다."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_bundle_agent import _answer, _finding, calc, session, step

from atech_review.config import load_yaml
from atech_review.contract_review.agent import _adjustment, check_answer, review_bundle, run_calc
from atech_review.contract_review_schema import BundleReview, ContractReviewResult
from atech_review.graph.handoff import _calculation, route
from atech_review.matching_schema import AccountingContext, DocumentLine, MatchingResult
from atech_review.web.adapter import normal_closed, review_reason, verified_amount
from changhoon_review.controls import _calculation_expected
from changhoon_review.models import ReviewPackage


def structured(s, amount, account="기장계정"):
    s.pages["journal.pdf"] = {1: f"T1 {account} {amount:,}원"}
    return _finding(
        txn_ids=["T1"],
        assertion="classification",
        ledger_check=None,
        recorded_account=account,
        recorded_basis="document",
        main_entry="수정차변 / 수정대변",
        journal_entry={"debit": "수정차변", "credit": "수정대변"},
        recorded_accounts=[account],
        treatment_relation="different",
        calc=calc("source_amount", source_amount=str(amount)),
        quotes=[{"file": "journal.pdf", "page": 1, "text": s.pages["journal.pdf"][1]}],
    )


@pytest.mark.parametrize("amount,account", [(170000, "대상원가"), (230000, "취득계정"), (410000, "부채계정")])
def test_separate_entries_keep_account_amount_and_evidence_through_handoff(amount, account):
    s = session()
    claim = structured(s, amount, account)
    original = deepcopy(claim)
    checked, errors, _ = check_answer(s, _answer(claim), last=False)
    assert not errors and claim == original
    adjustment = _adjustment(s.unit, checked[0], 1)
    assert adjustment.amount == amount
    assert adjustment.journal_entry.debit == "수정차변"
    review = ContractReviewResult(
        reviews=[
            BundleReview(
                review_id=s.unit.review_id,
                counterparty_names=s.unit.counterparty_names,
                txn_ids=["T1"],
                findings=[checked[0].finding],
            )
        ],
        adjustments=[adjustment],
    )
    package = route(s.unit.txns, review, s.closing, lambda f, p: s.pages[f][p]).packages[0]
    restored = ReviewPackage.model_validate_json(package.model_dump_json())
    result = restored.calculation.results[0]
    assert result.journal_entry == {"debit": "수정차변", "credit": "수정대변"}
    assert result.finding_id == checked[0].finding.finding_id
    assert result.evidence_reference_ids
    assert restored.case.findings[0]["account_bases"][0]["account"] == account
    assert _calculation_expected(result, restored)[0] == amount


def test_independent_document_accounts_do_not_require_one_combined_account_string():
    s = session()
    s.pages["journal.pdf"] = {1: "T1 수익계정 600,000원\nT1 채권계정 600,000원"}
    claim = structured(s, 600000, "수익계정")
    s.pages["journal.pdf"] = {1: "T1 수익계정 600,000원\nT1 채권계정 600,000원"}
    claim["quotes"] = [
        {"file": "journal.pdf", "page": 1, "text": line} for line in s.pages["journal.pdf"][1].splitlines()
    ]
    claim["recorded_accounts"].append("채권계정")
    claim["calc"] = calc("full", txn_ids=["T1"])
    out, errors, _ = check_answer(s, _answer(claim), last=False)
    assert not errors and out[0].calcs[-1].result == 600000


@pytest.mark.parametrize(
    "change", ["wrong_voucher", "wrong_account", "bad_quote", "mismatched_entry", "wrong_amount", "full"]
)
def test_structured_sources_do_not_relax_existing_controls(change):
    s = session()
    claim = structured(s, 250000)
    if change == "wrong_voucher":
        s.pages["journal.pdf"][1] = claim["quotes"][0]["text"] = "T2 기장계정 250,000원"
    if change == "wrong_account":
        claim["recorded_accounts"] = ["없는계정"]
    if change == "bad_quote":
        claim["quotes"] = [
            {
                "file": "c.pdf",
                "page": 1,
                "text": "연간 구매금액이 1,000,000원을 초과하면 전체 금액의 3%를 장려금으로 지급한다",
            }
        ]
    if change == "mismatched_entry":
        claim["journal_entry"]["credit"] = "다른대변"
    if change == "wrong_amount":
        s.pages["other.pdf"] = {1: "다른 대상 120,000원"}
        claim["quotes"].append({"file": "other.pdf", "page": 1, "text": "다른 대상 120,000원"})
        claim["calc"] = calc("source_amount", source_amount="120000")
    if change == "full":
        claim["calc"] = calc("full", txn_ids=["T1"])
    assert check_answer(s, _answer(claim), last=False)[1]
    out, errors, _ = check_answer(s, _answer(claim), last=True)
    assert not errors and out[0].amount_error and not out[0].calcs


def test_scoped_accounting_state_can_prove_a_document_account_without_fake_voucher():
    s = session()
    claim = structured(s, 170000)
    text = "계약 K-1 결산연도 2026 기장계정 170,000원"
    s.pages["journal.pdf"][1] = claim["quotes"][0]["text"] = text
    s.unit.accounting_contexts = [
        AccountingContext(
            file_name="journal.pdf",
            txn_ids=[],
            basis="확인된 계약 범위",
            line=DocumentLine(kind="accounting_state", contract_no="K-1", scope_year=2026, scope_quote=text),
        )
    ]
    out, errors, _ = check_answer(s, _answer(claim), last=False)
    assert not errors and out[0].finding.txn_ids == ["T1"]
    claim["quotes"][0]["text"] = "다른 범위 기장계정 170,000원"
    s.pages["journal.pdf"][1] += "\n" + claim["quotes"][0]["text"]
    assert check_answer(s, _answer(claim), last=False)[1]


@pytest.mark.parametrize("status", ["issue", "judgment"])
def test_unknown_condition_is_a_missing_fact_instead_of_confirmed_violation_or_interpretation(status):
    claim = _finding(
        status=status, condition_assessment="unknown", judgment_point="해석 차이" if status == "judgment" else None
    )
    s = session()
    assert check_answer(s, _answer(claim), last=False)[1]
    checked, errors, _ = check_answer(s, _answer(claim), last=True)
    assert not errors and checked[0].finding.status == "insufficient"
    assert checked[0].finding.missing_item and not checked[0].calcs
    assert checked[0].finding.judgment_point is None


def test_same_treatment_requests_reassessment_without_automatically_discarding_the_finding():
    s = session()
    claim = structured(s, 170000)
    claim["treatment_relation"] = "same"
    assert check_answer(s, _answer(claim), last=False)[1]
    held, _, _ = check_answer(s, _answer(claim), last=True)
    assert held[0].amount_error  # 응답이 계속 모순이면 자동 정상 처리하지 않는다.
    s.unit.evidence_files.append("journal.pdf")
    answers = iter([_answer(claim), _answer()])

    def ask(*args):
        return next(answers), 0

    findings, adjs, human, notes, _, calls = review_bundle(
        s.unit,
        s.ledger,
        MatchingResult(bundles=[], total_transactions=0),
        s.closing,
        load_yaml("contract_review.yaml"),
        ask,
        {**s.pages},
        [],
    )
    assert calls == 2 and not findings and not adjs and human is None


@pytest.mark.parametrize("payment,rate,periods", [(19000, "0.07", 4), (83000, "0.03", 7), (47000, "0.02", 5)])
def test_composed_measurement_reuses_verified_prior_value_and_independently_checks_link(payment, rate, periods):
    s = session()
    s.pages["measure.pdf"] = {
        1: f"회당 지급액 {payment:,}원 기간당 할인율 {float(rate) * 100:g}% 지급 횟수 {periods}회"
    }
    recipe = calc(
        "steps",
        steps=[
            step("present_value", payment=str(payment), rate=rate, periods=str(periods), timing="end"),
            step("effective_interest", start_amount="#1", rate=rate, elapsed="1"),
        ],
    )
    computations = run_calc(s, recipe)
    checked = SimpleNamespace(
        finding=check_answer(s, _answer(_finding()), False)[0][0].finding, calcs=computations, amount_error=None
    )
    adjustment = _adjustment(s.unit, checked, 1)
    bundle = _calculation([adjustment], {"T1", "T2", "T3"})
    package = SimpleNamespace(case=SimpleNamespace(transactions=s.unit.txns), calculation=bundle)
    for result in bundle.results:
        assert _calculation_expected(result, package)[0] == result.result
    linked = bundle.results[-1]
    assert linked.input_calculation_ids["start_amount"] == bundle.results[0].calculation_id
    changed = linked.model_copy(update={"inputs": {**linked.inputs, "start_amount": str(computations[0].result + 1)}})
    with pytest.raises(ValueError, match="선행 결과"):
        _calculation_expected(changed, package)
    with pytest.raises(ValueError, match="앞 단계"):
        run_calc(s, calc("steps", steps=[step("effective_interest", start_amount="#1", rate=rate, elapsed="1")]))
    forged = linked.model_copy(update={"input_calculation_ids": {"start_amount": linked.calculation_id}})
    with pytest.raises(ValueError, match="앞선"):
        _calculation_expected(forged, package)


def test_another_transaction_in_same_bundle_cannot_supply_an_uncited_amount():
    claim = _finding(
        assertion="cutoff", txn_ids=["T1"], ledger_check=None, calc=calc("source_amount", source_amount="700000")
    )
    assert "출처" in check_answer(session(), _answer(claim), False)[1][0]
    claim["calc"] = calc("full", txn_ids=["T2"])
    assert "이 묶음의 거래가 아님" in check_answer(session(), _answer(claim), False)[1][0]


def test_normal_label_requires_completed_control_and_keeps_human_decisions_distinct():
    closed = {
        "status": "Closed",
        "human_decision": "NotRequired",
        "processing_state": "Completed",
        "control_review": {"disposition": "Pass"},
        "case_id": "synthetic",
    }
    assert normal_closed(closed) and review_reason(closed) == "Normal"
    assert not normal_closed({**closed, "control_review": {"disposition": "Rework"}})
    assert not normal_closed({**closed, "human_decision": "Approved"})


def test_fallback_representative_is_not_sum_of_distinct_journal_entries():
    from atech_review.contract_review_schema import Adjustment

    review = ContractReviewResult(
        reviews=[],
        adjustments=[
            Adjustment(
                calc_id=str(k),
                review_id="unit",
                assertion="classification",
                txn_ids=["T1"],
                status="done",
                amount=amount,
            )
            for k, amount in enumerate([420000, 180000])
        ],
    )
    assert verified_amount({"review": review}, "unit", {"T1"}) == 420000
    assert verified_amount({"review": review}, "unit", {"T2"}) is None


@pytest.mark.parametrize("text", ["기장계정", "기장 계정", "기 장 계 정"])
def test_account_tokens_accept_layout_whitespace_but_not_different_account_names(text):
    from atech_review.contract_review.agent import _literal_token

    assert _literal_token("기장계정", f"T1 {text} 170,000원")
    assert not _literal_token("기장계정", f"T1 {text}잔액 170,000원")
    assert not _literal_token("T1", "T10 기장계정 170,000원")


def test_older_checkpoint_remains_readable_with_new_optional_provenance_fields():
    from atech_review.contract_review_schema import Finding

    old = Finding.model_validate(
        {
            "assertion": "classification",
            "status": "issue",
            "txn_ids": ["T1"],
            "summary": "기존 검토 기록",
            "main_entry": "차변 / 대변",
        }
    )
    assert old.journal_entry is None and old.account_bases == []
    assert old.model_validate_json(old.model_dump_json()) == old


def test_structured_answer_derives_legacy_display_without_redundant_fields():
    s = session()
    claim = structured(s, 170000)
    for name in ("main_entry", "recorded_account", "recorded_basis"):
        del claim[name]
    out, errors, _ = check_answer(s, _answer(claim), False)
    assert not errors
    assert out[0].finding.main_entry == "수정차변 / 수정대변"
    assert out[0].finding.recorded_account == "기장계정"


def test_unrecorded_obligation_requires_search_instead_of_fabricated_recorded_account():
    claim = _finding(
        recorded_accounts=[],
        journal_entry={"debit": "판매장려금", "credit": "미지급금"},
        treatment_relation="different",
    )
    out, errors, _ = check_answer(session(), _answer(claim), False)
    assert not errors and out[0].calcs
    claim["ledger_check"] = None
    assert check_answer(session(), _answer(claim), False)[1]


@pytest.mark.parametrize("year,amount", [(2031, 420000), (2038, 960000), (2042, 1500000)])
def test_period_dates_can_come_from_own_contract_but_not_another_shared_document(year, amount):
    from datetime import date

    s = session()
    s.closing = date(year, 12, 31)
    start, end = f"{year}-11-01", f"{year + 1}-10-31"
    s.pages["c.pdf"] = {1: f"당사 계약의 서비스 기간 {start} ~ {end} 대가 {amount:,}원"}
    s.pages["shared.pdf"] = {1: f"다른 대상 기간 {year}-10-01 ~ {year + 1}-09-30"}
    s.scope = f"당사 대가 {amount:,}원"
    computations = run_calc(
        s,
        calc(
            "steps",
            steps=[step("source_value", a=str(amount)), step("prorate", amount="#1", period_from=start, period_to=end)],
        ),
    )
    assert computations[-1].result == amount * 10 // 12
    with pytest.raises(ValueError, match="원문에 없음"):
        run_calc(
            s,
            calc(
                "steps",
                steps=[step("prorate", amount=str(amount), period_from=f"{year}-10-01", period_to=f"{year + 1}-09-30")],
            ),
        )


def test_response_contract_rejects_contradictory_conclusions_before_model_output_is_accepted():
    from jsonschema import Draft202012Validator

    from atech_review.contract_review.agent import _FINDING, ANSWER_SCHEMA

    Draft202012Validator.check_schema(ANSWER_SCHEMA)
    s = session()
    claim = structured(s, 170000)
    claim.update(
        condition_assessment="fulfilled",
        condition_evidence="direct_statement",
        entry_scope="measurement",
        occurrence_basis="not_applicable",
        shared_event_id=None,
    )
    claim["calc"]["steps"] = []
    claim["value_sources"] = []
    claim["required_entries"] = []
    claim = {k: v for k, v in claim.items() if k in _FINDING["properties"]}
    validator = Draft202012Validator(ANSWER_SCHEMA)
    assert validator.is_valid(_answer(claim))
    assert not validator.is_valid(_answer({**claim, "journal_entry": None}))
    assert validator.is_valid(_answer({**claim, "treatment_relation": "same"}))
    assert validator.is_valid(_answer({**claim, "condition_assessment": "unknown"}))
    assert not validator.is_valid(_answer({**claim, "recorded_accounts": []}))
    assert validator.is_valid(_answer({**claim, "value_sources": [{"value": "1", "file": "f", "page": 1, "text": "t"}]}))
    normal = {**claim, "status": "ok", "recorded_accounts": []}
    for key in ("expected", "recorded", "journal_entry", "treatment_relation", "calc", "ledger_check"):
        normal[key] = None
    assert validator.is_valid(_answer(normal))
    assert not validator.is_valid(_answer({**normal, "journal_entry": claim["journal_entry"]}))
    insufficient = {
        **normal,
        "status": "insufficient",
        "missing_item": "확정 인수자료",
        "decisive_fact": "조건 충족일 확인",
        "condition_assessment": "unknown",
    }
    assert validator.is_valid(_answer(insufficient))
    judgment = {**normal, "status": "judgment", "judgment_point": "확인된 조항의 해석 차이"}
    assert validator.is_valid(_answer(judgment))
    assert validator.is_valid(_answer({**judgment, "condition_assessment": "unknown"}))
    from test_bundle_agent import NO_HIT

    unrecorded = {**claim, "assertion": "completeness", "recorded_accounts": [], "ledger_check": NO_HIT}
    assert validator.is_valid(_answer(unrecorded))
    assert not validator.is_valid(_answer({**unrecorded, "ledger_check": None}))


def test_compound_measurement_has_same_amount_scope_as_standalone_measurement():
    s = session()
    claim = structured(s, 170000)
    s.pages["terms.pdf"] = {1: "대상 측정: 회당250,000원, 할인율4%, 지급횟수5회, 기말 지급"}
    claim["quotes"].append({"file": "terms.pdf", "page": 1, "text": s.pages["terms.pdf"][1]})
    claim["entry_scope"] = "measurement"
    claim["calc"] = calc(
        "steps", steps=[step("present_value", payment="250000", rate="0.04", periods="5", timing="end")]
    )
    checked, errors, _ = check_answer(s, _answer(claim), False)
    assert not errors and checked[0].calcs[-1].result > s.seen["T1"].amount
    # 측정 연산이 없는 일반 식에는 거래금액 상한을 계속 적용한다.
    claim["calc"] = calc("steps", steps=[step("multiply", factors=["250000", "5"])])
    assert "보다 큼" in check_answer(s, _answer(claim), False)[1][0]


@pytest.mark.parametrize("status", ["issue", "judgment"])
def test_disclosure_without_note_material_requests_evidence_instead_of_interpretation(status):
    claim = _finding(
        assertion="disclosure",
        status=status,
        condition_assessment="not_applicable",
        judgment_point="주석 범위의 해석" if status == "judgment" else None,
    )
    assert check_answer(session(), _answer(claim), False)[1]
    checked, errors, _ = check_answer(session(), _answer(claim), True)
    assert not errors and checked[0].finding.status == "insufficient"
    assert "주석" in checked[0].finding.missing_item and not checked[0].calcs


def test_state_row_linked_to_the_transaction_proves_the_account_without_quoting_it():
    """1번이 판정 거래에 연결한 기장 상태 행에 계정이 적혀 있으면, 에이전트가 그 행을 인용하지 않아도 계정 근거로 인정한다."""
    s = session()
    claim = structured(s, 170000)
    row = "결산연도 2026 기장계정 170,000원"
    s.pages["journal.pdf"][1] = "T1 지급 170,000원\n" + row
    context = AccountingContext(file_name="journal.pdf", txn_ids=["T1"], basis="1번 연결",
                                line=DocumentLine(kind="accounting_state", scope_year=2026, scope_quote=row))
    claim["quotes"][0]["text"] = "T1 지급 170,000원"
    s.unit.accounting_contexts = []
    unlinked = check_answer(s, _answer(claim), last=False)[1]
    s.unit.accounting_contexts = [context]
    out, errors, _ = check_answer(s, _answer(claim), last=False)
    assert unlinked and not errors and out[0].finding.status == "issue"
