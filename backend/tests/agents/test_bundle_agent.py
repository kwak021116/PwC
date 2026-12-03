"""묶음 판단 모드: 금액식 실행, 답 검증, 한 번에 답하고 실패분만 다시 묻기 (LLM 대신 정해진 답을 주는 가짜).

이름·번호·금액·문구는 모두 테스트를 위해 지어낸 값이다.
"""

from datetime import date

import pytest

from atech_review.config import load_yaml
from atech_review.contract_review.agent import (
    Session,
    _adjustment,
    amount_of,
    check_answer,
    review_bundle,
    run_amount,
    run_calc,
)
from atech_review.contract_review.unit import ReviewUnit
from atech_review.contract_review_schema import BundleReview, ContractReviewResult
from atech_review.graph.handoff import route
from atech_review.matching_schema import DocumentRef, MatchBasis, MatchingResult, TxnMatch
from atech_review.schema import SourceRef, Transaction
from changhoon_review.models import ReviewPackage

CLOSING = date(2026, 12, 31)
PAGES = {"c.pdf": {1: "제3조 연간 구매금액이 1,000,000원을 초과하면 전체 금액의 3%를 장려금으로 지급한다."},
         "e.pdf": {1: "용역기간 2026-12-01 ~ 2027-11-30 대가 1,200,000원 선지급"}}


def txn(i, amount, d=date(2026, 12, 1), party="거래처A"):
    return Transaction(txn_id=i, ledger="AR", date=d, counterparty_code="C1", counterparty_name=party,
                       amount=amount, source=SourceRef(file="l.xlsx", sheet="s", row=6))


TXNS = [txn("T1", 600_000), txn("T2", 700_000), txn("T3", 1_200_000)]


def unit(txns=TXNS):
    docs = [DocumentRef(file_name="c.pdf", role="contract"), DocumentRef(file_name="e.pdf", role="evidence")]
    return ReviewUnit(review_id="계약 K-1", contract_no="K-1", counterparty_names=["거래처A"], txns=txns,
                      matches={t.txn_id: TxnMatch(txn_id=t.txn_id, ledger="AR", documents=docs, status="linked",
                                                  basis=[MatchBasis(method="contract_no", detail="K-1")])
                               for t in txns}, contract_files=["c.pdf"], evidence_files=["e.pdf"])


def session(ledger=TXNS):
    return Session(unit(), list(ledger), CLOSING, dict(PAGES), seen={t.txn_id: t for t in TXNS})


def step(op, **kw):
    return {"op": op, "txn_ids": [], "factors": [], "a": None, "b": None, "amount": None,
            "period_from": None, "period_to": None} | kw


INCENTIVE = [step("sum_transactions", txn_ids=["T1", "T2"]), step("check_greater", a="#1", b="1000000"),
             step("multiply", factors=["#1", "0.03"])]


def calc(kind, **kw):
    return {"type": kind, "txn_ids": [], "period_from": None, "period_to": None, "threshold": None, "rate": None,
            "base": None, "evidence_amount": None, "source_amount": None, "payment": None, "periods": None,
            "timing": None, "start_amount": None, "end_amount": None, "elapsed": None, "quantity": None,
            "unit_cost": None, "unit_price": None, "unit_selling_cost": None, "outcomes": None, "balance": None,
            "recoverable": None, "booked": None} | kw


INCENTIVE_CALC = calc("incentive", txn_ids=["T1", "T2"], threshold="1000000", rate="0.03", base="total")


def test_amount_steps_need_sourced_inputs():
    s = session()
    assert amount_of(run_amount(s, INCENTIVE)) == 39_000  # 합계 1,300,000 > 기준 → × 원문 율 3%
    with pytest.raises(ValueError, match="출처"):
        run_amount(s, [step("sum_transactions", txn_ids=["T1"]), step("multiply", factors=["#1", "0.05"])])
    with pytest.raises(ValueError, match="전제"):  # 기준을 넘지 않으면 오류가 성립하지 않음
        run_amount(s, [step("sum_transactions", txn_ids=["T1"]), step("check_greater", a="#1", b="1000000")])
    assert amount_of(run_amount(s, [step("prorate", amount="1200000", period_from="2026-12-01",
                                         period_to="2027-11-30")])) == 1_100_000
    # a를 비우고 금액을 amount나 거래로 적은 나눗셈·차감 단계도 그 값을 쓴다
    assert amount_of(run_amount(s, [step("divide", txn_ids=["T3"], b="12")])) == 100_000
    assert amount_of(run_amount(s, [step("divide", amount="1200000", b="12")])) == 100_000
    with pytest.raises(ValueError, match="a 값이 필요함"):
        run_amount(s, [step("divide", b="12")])
    # 금액 대신 거래를 적은 안분 단계는 그 거래의 원장 금액을 안분한다 (T3 = 1,200,000)
    assert amount_of(run_amount(s, [step("prorate", txn_ids=["T3"], period_from="2026-12-01",
                                         period_to="2027-11-30")])) == 1_100_000
    with pytest.raises(ValueError, match="원문에 없음"):
        run_amount(s, [step("prorate", amount="1200000", period_from="2026-11-01", period_to="2027-11-30")])
    assert amount_of(run_amount(s, [step("source_value", a="1200000")])) == 1_200_000
    ratio = [step("sum_transactions", txn_ids=["T3"]), step("divide", a="#1", b="1200000")]
    assert amount_of(run_amount(s, ratio)) == 1
    with pytest.raises(ValueError, match="앞 단계"):
        run_amount(s, [step("multiply", factors=["#2", "0.03"])])


def query(**kw):
    return {"ledger": "AR", "counterparty": None, "contract_no": None, "date_from": None, "date_to": None,
            "amount_min": None, "amount_max": None, "quantity": None, "item_contains": None,
            "account_contains": None, "memo_contains": None} | kw


NO_HIT = query(amount_min=39_000, amount_max=39_000)


def _finding(**kw):
    return {"txn_ids": ["T1", "T2"], "assertion": "completeness", "status": "issue", "summary": "s",
            "expected": "장려금 계상", "recorded": "원장에 장려금 없음", "decisive_fact": None,
            "main_entry": "판매장려금 / 미지급금",
            "judgment_point": None,
            "quotes": [{"file": "c.pdf", "page": 1, "text": "연간 구매금액이 1,000,000원을 초과하면 전체 금액의 3%를 장려금으로 지급한다"}],
            "calc": INCENTIVE_CALC, "ledger_check": NO_HIT, "missing_item": None} | kw


def _answer(*findings, reviewed=("T1", "T2", "T3")):
    return {"need_documents": [], "reviewed_txn_ids": list(reviewed), "findings": list(findings)}


def test_answer_checks_quotes_amount_coverage_and_ledger():
    s = session()
    out, errors, _ = check_answer(s, _answer(_finding()), last=False)
    assert not errors and out[0].finding.status == "issue" and amount_of(out[0].calcs) == 39_000
    bad = _answer(_finding(quotes=[{"file": "c.pdf", "page": 1, "text": "원문에 없는 문장입니다"}]),
                  _finding(calc=None), _finding(txn_ids=["T9"]), reviewed=["T1"])
    out, errors, _ = check_answer(s, bad, last=False)
    assert not out and len(errors) == 4  # 빠진 거래, 인용 없음, 금액식 없음, 묶음 밖 거래
    out, errors, dropped = check_answer(s, bad, last=True)  # 마지막: 금액식이 없는 오류 의심은 금액 미확정으로
    assert [(c.finding.status, c.calcs, bool(c.amount_error)) for c in out] == [("issue", [], True)]
    review = ContractReviewResult(reviews=[BundleReview(review_id="계약 K-1", counterparty_names=["거래처A"],
                                                        txn_ids=["T1", "T2", "T3"], findings=[out[0].finding])],
                                  adjustments=[_adjustment(unit(), out[0], 1)])
    routed = route(TXNS, review, CLOSING, lambda f, p: None)  # 결론은 있으니 3·4번이 아니라 회계사가 금액 확인
    assert not routed.packages and [h["state"] for h in routed.human] == ["review"]
    assert review.adjustments[0].status == "review" and review.adjustments[0].amount is None
    assert not errors and len(dropped) == 4  # 버린 판정 3 (빠진 거래·인용 없음·묶음 밖) + 회계사 확인으로 넘긴 이유 1
    below = _finding(calc=INCENTIVE_CALC | {"txn_ids": ["T1"]})
    assert "전제" in check_answer(s, _answer(below), last=False)[1][0]  # 먼저 다시 묻는다
    out, _, dropped = check_answer(s, _answer(below), last=True)  # 끝까지 유지하면 버리지 않고 회계사 확인
    assert out[0].finding.status == "issue" and "전제" in out[0].amount_error and "전제" in dropped[0]
    # 원장 확인 조건에 맞는 거래가 있어도 끝까지 유지하면 같은 규칙
    claim = _finding(ledger_check=query(counterparty="거래처B", amount_min=39_000, amount_max=39_000))
    held = session([*TXNS, txn("T7", 39_000, party="거래처B")])
    out = check_answer(held, _answer(claim), last=True)[0]
    assert out[0].amount_error.startswith("원장 확인 조건에 맞는 거래")
    # "원장에 없음" 주장은 원장 전체에서 확인: 같은 조건의 거래가 있으면 받지 않는다
    claim = _finding(ledger_check=query(counterparty="거래처B", amount_min=39_000, amount_max=39_000))
    assert not check_answer(s, _answer(claim), last=False)[1]
    elsewhere = session([*TXNS, txn("T7", 39_000, party="거래처B")])
    assert "원장 확인 조건에 맞는 거래" in check_answer(elsewhere, _answer(claim), last=False)[1][0]


def test_amount_must_stay_within_the_transactions_unless_unrecorded():
    s = session()
    too_big = _finding(assertion="cutoff", txn_ids=["T1"], calc=calc("source_amount", source_amount="1200000"),
                       quotes=[{"file": "e.pdf", "page": 1, "text": "대가 1,200,000원 선지급"}])
    assert "보다 큼" in check_answer(s, _answer(too_big), last=False)[1][0]


def test_accuracy_issue_is_rejected_when_the_ledger_amount_is_in_its_evidence():
    s = session()
    raw = _answer(_finding(txn_ids=["T3"], assertion="accuracy", calc=calc("amount_diff", evidence_amount="1200000"),
                           quotes=[{"file": "e.pdf", "page": 1, "text": "대가 1,200,000원 선지급"}]))
    out, errors, _ = check_answer(s, raw, last=False)
    assert not out and "증빙 원문에 있음" in errors[0]


def test_review_bundle_answers_once_retries_failures_and_hands_off():
    answers = iter([_answer(_finding(calc=None)), _answer(_finding())])  # 1차: 금액식 없음 → 이유를 붙여 다시
    prompts = []

    def ask(instructions, prompt, schema, name):
        prompts.append(prompt)
        return next(answers), 0.001

    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)  # 문서 목록용 (이 테스트에서는 비어 있음)
    findings, adjs, human, _, _, calls = review_bundle(unit(), TXNS, matching, CLOSING, cfg, ask, PAGES)
    assert human is None and calls == 2 and [a.amount for a in adjs] == [39_000]
    assert "calc" in prompts[1]  # 실패 이유가 다음 요청에 붙는다
    review = ContractReviewResult(reviews=[BundleReview(review_id="계약 K-1", counterparty_names=["거래처A"],
                                                        txn_ids=["T1", "T2", "T3"], findings=findings)],
                                  adjustments=adjs)
    out = route(TXNS, review, CLOSING, lambda f, p: PAGES.get(f, {}).get(p))
    package = ReviewPackage.model_validate(out.packages[0].model_dump(mode="json"))
    assert [(r.operation, r.result) for r in package.calculation.results] == [("sum_transactions", 1_300_000),
                                                                              ("multiply", 39_000)]


def test_issue_must_show_expected_vs_recorded_ledger_check_and_positive_amount():
    s = session()
    errors = check_answer(s, _answer(_finding(expected=None)), last=False)[1]
    assert "expected" in errors[0]
    errors = check_answer(s, _answer(_finding(assertion="completeness", ledger_check=None)), last=False)[1]
    assert "ledger_check" in errors[0]  # 원장에 없다는 판정은 원장 확인이 필수
    errors = check_answer(s, _answer(_finding(main_entry="")), last=False)[1]
    assert "findings에서 뺄 것" in errors[0]  # 바로잡을 분개가 없으면 오류가 아니라고 알려 준다
    out, errors, _ = check_answer(s, _answer(_finding()), last=False)
    assert not errors and "기준: 장려금 계상" in out[0].finding.summary


def test_agent_picks_a_calculation_type_and_code_computes_the_amount():
    s = session()
    assert amount_of(run_calc(s, calc("full", txn_ids=["T1", "T2"]))) == 1_300_000
    assert amount_of(run_calc(s, calc("prorate", txn_ids=["T3"], period_from="2026-12-01",
                                      period_to="2027-11-30"))) == 1_100_000  # 12개월 중 결산일 후 11개월
    assert amount_of(run_calc(s, INCENTIVE_CALC)) == 39_000
    assert amount_of(run_calc(s, INCENTIVE_CALC | {"base": "excess"})) == 9_000  # (1,300,000 − 1,000,000) × 3%
    assert amount_of(run_calc(s, calc("rate_of", txn_ids=["T1", "T2"], rate="0.03"))) == 39_000
    assert amount_of(run_calc(s, calc("amount_diff", txn_ids=["T1"], evidence_amount="1000000"))) == 400_000  # 큰 − 작은
    assert amount_of(run_calc(s, calc("source_amount", source_amount="1200000"))) == 1_200_000
    with pytest.raises(ValueError, match="출처"):  # 값은 원장·원문에 있어야 한다
        run_calc(s, calc("rate_of", txn_ids=["T1"], rate="0.05"))
    with pytest.raises(ValueError, match="전제"):  # 기준을 넘지 않으면 장려금 오류가 성립하지 않음
        run_calc(s, INCENTIVE_CALC | {"txn_ids": ["T1"]})
    out, errors, _ = check_answer(s, _answer(_finding(calc=calc("none"))), last=False)  # 정할 수 없다고 하면
    assert errors and "calc none" in errors[0] and not out
    out, errors, _ = check_answer(s, _answer(_finding(calc=calc("none"))), last=True)
    assert not errors and "정해진 계산 종류" in out[0].amount_error


ESTIMATE_PAGE = ("지급 10,000,000원 3회 연말 후급, 할인율 4%. 기장 20,000,000원. "
                 "차입 50,000,000원 6개월 후 53,000,000원 상환. 재고 50개 단가 40,000원, 판매가 35,000원, 판매비 2,000원. "
                 "판매 40대 보증: 무상 60%, 수리 30% 100,000원, "
                 "교체 10% 300,000원, 기장 충당금 2,400,000원. 채권 잔액 9,000,000원 중 회수 예상 3,000,000원, "
                 "기장 충당금 1,000,000원.")


def estimate_session():
    s = session()
    s.pages = dict(PAGES) | {"x.pdf": {1: ESTIMATE_PAGE}}
    return s


def test_estimate_types_follow_the_measurement_basis():
    s = estimate_session()
    pv = calc("present_value", payment="10000000", rate="0.04", periods="3", timing="end")
    assert amount_of(run_calc(s, pv)) == 27_750_910  # 정기 지급액의 현재가치
    assert amount_of(run_calc(s, pv | {"booked": "20000000"})) == 7_750_910  # − 이미 기장한 금액
    assert amount_of(run_calc(s, calc("effective_interest", start_amount="50000000", end_amount="53000000",
                                      periods="6", elapsed="1"))) == 487_940  # 이자율이 없으면 만기 금액으로 역산
    nrv = calc("lower_of_cost_nrv", quantity="50", unit_cost="40000", unit_price="35000", unit_selling_cost="2000")
    assert amount_of(run_calc(s, nrv)) == 350_000  # 50 × (40,000 − (35,000 − 2,000))
    with pytest.raises(ValueError, match="고칠 것이 없음"):  # 순실현가능가치가 원가 이상이면 오류가 아님
        run_calc(s, nrv | {"unit_price": "53000000"})
    ev = calc("expected_value", quantity="40", outcomes=[{"probability": "0.6", "amount": "0"},
                                                          {"probability": "0.3", "amount": "100000"},
                                                          {"probability": "0.1", "amount": "300000"}])
    assert amount_of(run_calc(s, ev)) == 2_400_000  # 40 × (0.3 × 100,000 + 0.1 × 300,000)
    with pytest.raises(ValueError, match="고칠 것이 없음"):  # 필요한 금액이 이미 기장됨
        run_calc(s, ev | {"booked": "2400000"})
    with pytest.raises(ValueError, match="고칠 것이 없음"):  # 기장액이 더 커도 되돌리는 분개가 아니면 오류로 만들지 않는다
        run_calc(s, pv | {"booked": "53000000"})
    # 과다 기장을 기장 계정 대변으로 되돌리는 분개면 차이(기장 − 필요)가 수정 금액이다
    assert amount_of(run_calc(s, pv | {"booked": "53000000", "_reverses_booked": True})) == 25_249_090
    with pytest.raises(ValueError, match="고칠 것이 없음"):  # 같으면 되돌릴 것도 없다
        run_calc(s, ev | {"booked": "2400000", "_reverses_booked": True})
    with pytest.raises(ValueError, match="확률 합"):
        run_calc(s, ev | {"outcomes": ev["outcomes"][1:]})
    short = calc("recoverable_shortfall", balance="9000000", recoverable="3000000", booked="1000000")
    assert amount_of(run_calc(s, short)) == 5_000_000  # (9,000,000 − 3,000,000) − 기장 1,000,000
    with pytest.raises(ValueError, match="출처"):  # 원문에 없는 율
        run_calc(s, pv | {"rate": "0.05"})


def test_values_must_come_from_the_quoted_page_or_the_transactions_rows():
    s = estimate_session()
    claim = _finding(assertion="valuation", txn_ids=["T1"],
                     calc=calc("recoverable_shortfall", balance="9000000", recoverable="3000000"))
    errors = check_answer(s, _answer(claim), last=False)[1]  # 값은 x.pdf에만 있는데 c.pdf만 인용
    assert "출처" in errors[0]
    quote = {"file": "x.pdf", "page": 1, "text": "채권 잔액 9,000,000원 중 회수 예상 3,000,000원"}
    quoted = claim | {"quotes": [quote]}
    out, errors, _ = check_answer(s, _answer(quoted), last=False)
    assert not errors and amount_of(out[0].calcs) == 6_000_000


def test_insufficient_needs_the_fact_that_would_decide_it():
    s = session()
    vague = _finding(status="insufficient", calc=None, ledger_check=None, missing_item="연간 전체 내역")
    errors = check_answer(s, _answer(vague), last=False)[1]
    assert "decisive_fact" in errors[0]
    out, _, dropped = check_answer(s, _answer(vague), last=True)
    assert not out and "decisive_fact" in dropped[0]  # 결론을 바꿀 사실을 못 적으면 자료요청이 아니다
    sharp = vague | {"decisive_fact": "연간 실적이 1,000,000원을 넘으면 장려금 누락"}
    out, errors, _ = check_answer(s, _answer(sharp), last=False)
    assert not errors and "확인할 사실" in out[0].finding.summary


def test_judgment_needs_the_point_where_conclusions_split():
    s = session()
    open_ = _finding(status="judgment", calc=None, ledger_check=None, expected=None, recorded=None)
    errors = check_answer(s, _answer(open_), last=False)[1]
    assert "judgment_point" in errors[0]
    out, _, dropped = check_answer(s, _answer(open_), last=True)
    assert not out and "judgment_point" in dropped[0]  # 갈리는 지점을 못 적으면 판단 필요가 아니다
    split = open_ | {"judgment_point": "연간 실적 기준으로 보면 적정, 월 기준으로 보면 장려금 누락"}
    out, errors, _ = check_answer(s, _answer(split), last=False)
    f = out[0].finding
    assert not errors and f.status == "judgment" and "판단할 점" in f.summary


def test_judgment_goes_to_review_and_insufficient_to_hold():
    s = session()
    judged = _finding(status="judgment", txn_ids=["T1"], calc=None, ledger_check=None, expected=None, recorded=None,
                      judgment_point="해석 A면 적정, 해석 B면 오류")
    waiting = _finding(status="insufficient", txn_ids=["T2"], calc=None, ledger_check=None, expected=None,
                       recorded=None, missing_item="검수확인서", decisive_fact="검수일이 결산일 뒤면 기간귀속 오류")
    findings = [c.finding for c in check_answer(s, _answer(judged, waiting), last=False)[0]]
    review = ContractReviewResult(reviews=[BundleReview(review_id="계약 K-1", counterparty_names=["거래처A"],
                                                        txn_ids=["T1", "T2", "T3"], findings=findings)])
    out = route(TXNS, review, CLOSING, lambda f, p: None)
    assert not out.packages and not out.closed
    assert sorted((h["state"], h["reason"].split(":")[0]) for h in out.human) == [("hold", "자료요청"),
                                                                                  ("review", "판단 필요")]
    # 한 검토 단위가 두 항목으로 넘어가도 사람 검토 목록의 id는 겹치지 않는다
    from types import SimpleNamespace
    from atech_review.graph.pipeline import review_queue
    state = {"intake": SimpleNamespace(issues=[]), "review": review, "human": out.human,
             "matching": SimpleNamespace(unlinked_documents=[], data_requests=[], bundles=[]),
             "matching_report": SimpleNamespace(unresolved=[])}
    ids = [q["id"] for q in review_queue(state)]
    assert len(ids) == 2 and len(set(ids)) == 2


def test_two_findings_on_the_same_calculation_hand_off_once():
    answers = iter([_answer(_finding(), _finding(summary="같은 판단을 다른 말로"))])
    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)
    findings, adjs, *_ = review_bundle(unit(), TXNS, matching, CLOSING, cfg,
                                       lambda *a: (next(answers), 0.0), PAGES)
    review = ContractReviewResult(reviews=[BundleReview(review_id="계약 K-1", counterparty_names=["거래처A"],
                                                        txn_ids=["T1", "T2", "T3"], findings=findings)],
                                  adjustments=adjs)
    out = route(TXNS, review, CLOSING, lambda f, p: PAGES.get(f, {}).get(p))
    ids = [r.calculation_id for r in out.packages[0].calculation.results]
    assert len(findings) == 2 and len(ids) == len(set(ids))


def test_occurrence_issue_gets_the_transactions_own_row_back_once():
    # 전표번호가 없는 증빙: 원장 금액으로 그 거래의 행을 찾는다 (같은 거래처의 다른 금액 행은 아님)
    pages = dict(PAGES) | {"e.pdf": {1: "거래처A 공급가액 900,000원", 2: "거래처A 2026-12-01\n공급가액 600,000원\n이행·검수"}}
    s = Session(unit(), list(TXNS), CLOSING, pages, seen={t.txn_id: t for t in TXNS}, row_check=True)
    claim = _finding(assertion="occurrence", txn_ids=["T1"], ledger_check=None,
                     calc=calc("full", txn_ids=["T1"]),
                     quotes=[{"file": "e.pdf", "page": 1, "text": "거래처A 공급가액 900,000원"}])
    errors = check_answer(s, _answer(claim), last=False)[1]
    assert "e.pdf 2쪽" in errors[0] and "600,000원" in errors[0]  # 판정을 버리지 않고 행을 보여 준다
    out, errors, _ = check_answer(s, _answer(claim), last=False)  # 보고도 같은 판단이면 받는다
    assert not errors and out[0].finding.assertion == "occurrence"


def test_occurrence_claim_is_refuted_when_each_transaction_has_its_own_numbered_row():
    # 같은 금액 두 건이 증빙에 각자 전표번호로 적혀 있으면 "발생 근거 없음(중복)"은 원문과 맞지 않는다
    twins = [txn("T1", 600_000), txn("T2", 600_000, d=date(2026, 12, 11))]
    pages = dict(PAGES) | {"e.pdf": {1: "T1 거래처A 공급가액 600,000원 2026-12-01\n\n\n\n\n\n\n"
                                        "T2 거래처A 공급가액 600,000원 2026-12-11"}}
    s = Session(unit(twins), list(twins), CLOSING, pages, seen={t.txn_id: t for t in twins})
    claim = _finding(assertion="occurrence", txn_ids=["T1", "T2"], ledger_check=None, calc=calc("full", txn_ids=["T2"]),
                     quotes=[{"file": "e.pdf", "page": 1, "text": "T1 거래처A 공급가액 600,000원"}])
    errors = check_answer(s, _answer(claim, reviewed=("T1", "T2")), last=False)[1]
    assert "전표번호가 적힌 증빙 행" in errors[0]
    out, _, _ = check_answer(s, _answer(claim, reviewed=("T1", "T2")), last=True)  # 끝까지 유지하면 회계사 확인
    assert out[0].amount_error and "전표번호" in out[0].amount_error
    only_one = dict(PAGES) | {"e.pdf": {1: "T1 거래처A 공급가액 600,000원 2026-12-01"}}  # 한 건만 적힘: 중복 주장 성립
    s = Session(unit(twins), list(twins), CLOSING, only_one, seen={t.txn_id: t for t in twins})
    out, errors, _ = check_answer(s, _answer(claim, reviewed=("T1", "T2")), last=False)
    assert not errors and not out[0].amount_error


def test_find_row_prefers_the_row_with_the_transactions_date_and_id():
    from atech_review.contract_review.agent import find_row
    t = txn("T5", 600_000, d=date(2026, 12, 18))
    pages = {1: "T4 거래처A 2026-12-08\n공급가액 600,000원", 2: "T5 거래처A 2026-12-18\n공급가액 600,000원"}
    assert find_row(t, pages)[0] == 2
    assert find_row(t, {1: "공급가액 700,000원"}) is None



def test_disclosure_is_never_confirmed_as_an_error():
    s = session()
    errors = check_answer(s, _answer(_finding(assertion="disclosure")), last=False)[1]
    assert "insufficient" in errors[0]  # 주석 자료가 없으므로 오류로 확정하지 않는다
    gap = _finding(assertion="disclosure", status="insufficient", expected=None, recorded=None, main_entry=None,
                   calc=None, decisive_fact="보증 정본이 서명됐는지", missing_item="서명된 보증약정")
    out, errors, _ = check_answer(s, _answer(gap), last=False)
    assert not errors and out[0].finding.status == "insufficient"


def _judgment_only(finding):
    return {k: v for k, v in finding.items() if k not in ("calc", "value_sources")}


def test_split_calls_ask_for_the_amount_without_reopening_the_judgment():
    """1차는 판정만, 2차는 금액 계산만 묻는다. 계산 검증이 실패하면 판정은 두고 계산만 다시 묻는다."""
    calls = []
    calc_answers = iter([{"calcs": [{"finding": 1, "calc": INCENTIVE_CALC | {"rate": "0.05"}, "value_sources": []}]},
                         {"calcs": [{"finding": 1, "calc": INCENTIVE_CALC, "value_sources": []}]}])

    def ask(instructions, prompt, schema, name):
        calls.append((name, prompt))
        if name == "bundle_review":
            assert "calc" not in str(schema["properties"]["findings"]["items"]["anyOf"][0]["properties"])
            return _answer(_judgment_only(_finding())), 0.0
        assert "바꾸거나 철회하지 않" in instructions
        return next(calc_answers), 0.0

    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)
    findings, adjs, human, notes, _, n = review_bundle(unit(), TXNS, matching, CLOSING, cfg, ask, PAGES)
    assert [c[0] for c in calls] == ["bundle_review", "bundle_calc", "bundle_calc"] and n == 3
    assert "직전 계산" in calls[2][1] and "출처" in calls[2][1]  # 직전 계산과 실패 이유를 붙여 계산만 다시
    assert human is None and [a.amount for a in adjs] == [39_000] and findings[0].status == "issue"


def test_split_calc_that_never_passes_goes_to_review_and_keeps_the_judgment():
    def ask(instructions, prompt, schema, name):
        if name == "bundle_review":
            return _answer(_judgment_only(_finding())), 0.0
        return {"calcs": [{"finding": 1, "calc": INCENTIVE_CALC | {"rate": "0.05"}, "value_sources": []}]}, 0.0

    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)
    findings, adjs, _, notes, _, n = review_bundle(unit(), TXNS, matching, CLOSING, cfg, ask, PAGES)
    assert n == 1 + 1 + cfg["agent"]["calc_retries"]
    assert findings[0].status == "issue" and [a.status for a in adjs] == ["review"]
    assert any("회계사 확인" in x for x in notes)


def test_split_premise_that_stays_false_reopens_the_judgment_once():
    """코드 계산이 전제가 거짓(기준 미달)임을 확인하면 판정을 한 번 다시 묻는다. 철회하면 오류가 남지 않는다."""
    names, prompts = [], []
    waiting = _judgment_only(_finding(status="insufficient", txn_ids=["T3"], ledger_check=None, expected=None,
                                      recorded=None, missing_item="검수확인서", decisive_fact="검수일이 결산일 뒤면 오류"))
    judgments = iter([_answer(_judgment_only(_finding()), waiting), _answer()])  # 재질문 답은 다른 판정까지 뺀다

    def ask(instructions, prompt, schema, name):
        names.append(name)
        prompts.append(prompt)
        if name == "bundle_review":
            return next(judgments), 0.0
        return {"calcs": [{"finding": 1, "calc": INCENTIVE_CALC | {"txn_ids": ["T1"]}, "value_sources": []}]}, 0.0

    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)
    findings, adjs, _, notes, _, n = review_bundle(unit(), TXNS, matching, CLOSING, cfg, ask, PAGES)
    assert names == ["bundle_review", "bundle_calc", "bundle_review"] and n == 3  # 계산을 다시 묻지 않고 판정을 다시
    assert "전제" in prompts[2] and not adjs
    assert [(f.status, f.txn_ids) for f in findings] == [("insufficient", ["T3"])]  # 되돌리지 않은 판정은 첫 답대로


def test_unused_value_source_row_does_not_block_a_sourced_calculation():
    """금액식이 출처를 모두 확인하고 통과하면, 값 출처 목록의 쓸모없는 행 문제는 따지지 않는다."""
    s = session()
    stray = [{"value": "1", "file": "c.pdf", "page": 1, "text": "원문에 없는 행"}]
    out, errors, _ = check_answer(s, _answer(_finding(value_sources=stray)), last=False)
    assert not errors and amount_of(out[0].calcs) == 39_000
    broken = _finding(calc=INCENTIVE_CALC | {"rate": "0.05"}, value_sources=stray)  # 계산이 실패하면 함께 알린다
    assert "value_sources" in check_answer(s, _answer(broken), last=False)[1][0]


def test_same_entry_and_amount_on_the_same_transactions_is_merged_once():
    """한 거래를 두 주장으로 잡아 같은 분개·같은 금액이 나오면 하나로 합친다. 금액이 다르면 둘 다 둔다."""
    entry = {"debit": "판매장려금", "credit": "미지급금"}
    answers = iter([_answer(_finding(journal_entry=entry), _finding(journal_entry=entry, summary="다른 말"))])
    cfg = load_yaml("contract_review.yaml")
    matching = MatchingResult(bundles=[], total_transactions=0)
    findings, adjs, _, notes, *_ = review_bundle(unit(), TXNS, matching, CLOSING, cfg,
                                                 lambda *a: (next(answers), 0.0), PAGES)
    assert len(findings) == 1 and [a.amount for a in adjs] == [39_000] and any("하나로 합침" in x for x in notes)
    other = _finding(journal_entry=entry, calc=INCENTIVE_CALC | {"base": "excess"})  # 9,000: 금액이 다름
    answers = iter([_answer(_finding(journal_entry=entry), other)])
    findings, *_ = review_bundle(unit(), TXNS, matching, CLOSING, cfg, lambda *a: (next(answers), 0.0), PAGES)
    assert len(findings) == 2


def test_issue_silently_dropped_on_retry_stays_for_accountant():
    """근거 표기 때문에 다시 물었는데 다음 답에서 오류 판정이 아무 판정 없이 사라지면 적정으로 끝내지 않는다."""
    bad = _finding(calc=None, treatment_relation="different")  # 금액식 없음 → 다시 묻는다
    answers = iter([_answer(bad), _answer()])
    cfg = load_yaml("contract_review.yaml")
    findings, adjs, human, notes, *_ = review_bundle(unit(), TXNS, MatchingResult(bundles=[], total_transactions=0),
                                                     CLOSING, cfg, lambda *a: (next(answers), 0.0), PAGES)
    assert [f.status for f in findings] == ["issue"] and any("이유 없이 빠져" in x for x in notes)
    assert all(a.status == "review" for a in adjs)


def test_split_calc_none_then_silent_drop_stays_for_accountant():
    """계산 단계가 금액을 정할 값이 없다고 해 판정을 다시 물었는데 답에서 말없이 빠지면 적정이 아니라 회계사 확인."""
    judgments = iter([_answer(_judgment_only(_finding())), _answer()])

    def ask(instructions, prompt, schema, name):
        if name == "bundle_review":
            return next(judgments), 0.0
        return {"calcs": [{"finding": 1, "calc": {"type": "none"}, "value_sources": []}]}, 0.0

    cfg = load_yaml("contract_review.yaml")
    findings, adjs, _, notes, *_ = review_bundle(unit(), TXNS, MatchingResult(bundles=[], total_transactions=0),
                                                 CLOSING, cfg, ask, PAGES)
    assert [f.status for f in findings] == ["issue"] and [a.status for a in adjs] == ["review"]
    assert any("값이 없다고" in x for x in notes)


def test_amount_written_after_account_name_is_stripped_not_rejected():
    from atech_review.contract_review.agent import _entry
    item = {"journal_entry": {"debit": "매출 180,000,000원", "credit": "금융부채(180,000,000원)"}}
    entry, problem = _entry(item)
    assert problem is None and (entry.debit, entry.credit) == ("매출", "금융부채")
    assert item["journal_entry"]["debit"] == "매출"
    assert _entry({"journal_entry": {"debit": "매출 1,000원 차감분", "credit": "매출채권"}})[1]


def test_prepaid_expense_amount_must_be_the_post_closing_share():
    """선급비용으로 옮기는 금액은 결산일 후 기간의 몫이다. 원장 전액(full)은 받지 않고 prorate로 계산하게 한다."""
    s = session()
    prepaid = _finding(txn_ids=["T3"], assertion="cutoff", ledger_check=None, expected="선급비용", recorded="비용",
                       main_entry=None, journal_entry={"debit": "선급비용", "credit": "지급수수료"},
                       quotes=[{"file": "e.pdf", "page": 1, "text": "용역기간 2026-12-01 ~ 2027-11-30 대가 1,200,000원 선지급"}],
                       calc=calc("full", txn_ids=["T3"]))
    _, errors, _ = check_answer(s, _answer(prepaid), last=False)
    assert any("결산일 후 기간" in e for e in errors)
    prepaid["calc"] = calc("prorate", txn_ids=["T3"], period_from="2026-12-01", period_to="2027-11-30")
    out, errors, _ = check_answer(session(), _answer(prepaid), last=False)
    assert not [e for e in errors if "선급비용" in e] and amount_of(out[0].calcs) == 1_100_000
