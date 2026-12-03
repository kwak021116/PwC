"""적용 기준일·개별 이행·부분 계산의 일반 경계 검증. 실제 평가 데이터의 이름·금액은 사용하지 않는다."""
from datetime import date

import pytest

from atech_review.contract_review.agent import Session, _scope, check_answer
from atech_review.schema import Transaction
from atech_review.contract_review_schema import Adjustment, BundleReview, ContractReviewResult, Finding, Quote, Step
from atech_review.graph.handoff import route
from atech_review.matching.context import attach_accounting_contexts
from atech_review.matching.documents import closing_year, verify_facts
from atech_review.matching.link import link_by_code
from atech_review.matching_schema import DocumentFacts, DocumentLine
from test_bundle_agent import _answer, _finding, calc, session, txn, unit
from test_accounting_context import make_result, txn as context_txn


@pytest.mark.parametrize("year", [2034, 2039, 2041])
def test_closing_scope_is_not_the_subsequent_confirmation_date(year):
    header = f"{year}-12-31까지 계정의 기장내역과 결산조정 전체를 조회함. {year+1}-02-12까지 추가 수정전표 없음."
    assert closing_year([header])[0] == year
    row = "대상거래처 / 기장 손실충당금 0원"
    facts = verify_facts({"kind":"summary", "lines":[dict(kind="accounting_state",counterparty="대상거래처",
                         amount=0,scope_quote=row,scope_context=[header])]},header+"\n"+row,"state.pdf",[])
    assert facts.lines[0].scope_year == year and not facts.lines[0].scope_error


def test_two_actual_closing_scopes_remain_ambiguous():
    assert closing_year(["2034년 결산 계정 조회. 2035년 결산 계정 조회."])[0] is None
    assert closing_year(["작성일 2034-12-31. 2035-01-31까지 추가 수정전표 없음."])[0] is None
    row="대상거래처 기장액 0원"
    header="2034-12-31까지 계정 조회. 2035-02-10까지 추가 수정 없음."
    doc=verify_facts({"kind":"summary","lines":[dict(kind="accounting_state",counterparty="대상거래처",
                     amount=0,scope_year=2035,scope_quote=row,scope_context=[header])]},header+"\n"+row,"s.pdf",[])
    assert "기준연도" in doc.lines[0].scope_error


def test_future_contract_total_is_context_and_not_a_performed_transaction():
    row = DocumentLine(kind="contract_term",counterparty="해당거래처",contract_no="K-A",amount=540,
                       scope_quote="약정 총액 540원",period_from=date(2031,1,1),period_to=date(2033,12,31))
    txns = [context_txn("X",amount=180)]
    result, facts, _ = make_result(txns, [row])
    doc = facts["statement.pdf"]
    links = link_by_code(txns, {doc.file_name:doc})
    assert not links.links and not links.ambiguous
    assert not attach_accounting_contexts(result, facts)
    assert result.bundles[0].accounting_contexts[0].line.amount == 540
    assert result.bundles[0].transactions[0].amount == 180
    assert all(not m.has_evidence for m in result.bundles[0].matches)
    from atech_review.matching_schema import MatchingResult
    restored=MatchingResult.model_validate_json(result.model_dump_json())
    assert restored.bundles[0].accounting_contexts[0].line.kind=="contract_term"
    from atech_review.graph.pipeline import serializer
    codec=serializer()
    restored=codec.loads_typed(codec.dumps_typed(result))
    assert restored.bundles[0].accounting_contexts[0].line.kind=="contract_term"


def test_future_terms_attach_to_explicit_contract_without_a_future_voucher():
    row=DocumentLine(kind="contract_term",counterparty="해당거래처",contract_no="K-A",scope_year=2032,
                     period_from=date(2032,1,1),period_to=date(2032,12,31),amount=811,scope_quote="차기 약정 811원")
    result,facts,_=make_result([context_txn("PAID",year=2031)], [row])
    assert not attach_accounting_contexts(result,facts)
    assert result.bundles[0].accounting_contexts[0].txn_ids==[]
    facts["statement.pdf"].kind="contract"
    result,facts2,_=make_result([context_txn("PAID",year=2031)], [])
    facts2["statement.pdf"]=facts["statement.pdf"]
    assert not attach_accounting_contexts(result,facts2) and not result.bundles[0].accounting_contexts


def receipts(shared=None, missing_second=False):
    txns = [txn("R-1",731,date(2034,4,3)),txn("R-2",731,date(2034,4,19))]
    u = unit(txns)
    text = "R-1 거래처A 공급가액 731원 완료·수령일 2034-04-03" + (" 작업 J-98" if shared else "")
    if not missing_second:
        text += "\nR-2 거래처A 공급가액 731원 완료·수령일 2034-04-19" + (" 작업 J-98" if shared else "")
    return Session(u,txns,date(2034,12,31),{"e.pdf":{1:text}},seen={t.txn_id:t for t in txns}), text


@pytest.mark.parametrize("status",["issue","insufficient"])
def test_separate_receipts_do_not_become_duplicate_suspicion_only_because_amounts_repeat(status):
    s,text = receipts()
    claim = _finding(assertion="occurrence",status=status,txn_ids=["R-1","R-2"],
                     occurrence_basis="duplicate_underlying_event",shared_event_id=None,
                     decisive_fact="같은 작업인지 확인",missing_item="작업번호" if status=="insufficient" else None,
                     quotes=[{"file":"e.pdf","page":1,"text":text}])
    assert check_answer(s,_answer(claim,reviewed=["R-1","R-2"]),last=False)[1]
    out,_,notes = check_answer(s,_answer(claim,reviewed=["R-1","R-2"]),last=True)
    assert not out and any("기초 사실" in n for n in notes)
    s,text = receipts(missing_second=True)
    claim["quotes"]=[{"file":"e.pdf","page":1,"text":text}]
    assert check_answer(s,_answer(claim,reviewed=["R-1","R-2"]),last=True)[0]  # 자료가 실제로 부족하면 숨기지 않는다.


def test_shared_underlying_job_is_not_hidden_by_individual_vouchers():
    s,text=receipts(shared=True)
    claim=_finding(assertion="occurrence",status="insufficient",txn_ids=["R-1","R-2"],
                   occurrence_basis="duplicate_underlying_event",shared_event_id="J-98",decisive_fact="같은 작업의 중복인지 확인",
                   missing_item="정정 명세",quotes=[{"file":"e.pdf","page":1,"text":text}])
    out,errors,_=check_answer(s,_answer(claim,reviewed=["R-1","R-2"]),last=False)
    assert not errors and out[0].finding.status=="insufficient"


@pytest.mark.parametrize("status",["issue","insufficient"])
def test_explicit_adverse_fact_is_kept_even_when_receipt_dates_differ(status):
    s,text=receipts()
    note="R-1과 R-2는 중복 청구로 확인되어 정정 대상이다."
    s.pages["e.pdf"][1]+="\n"+note
    claim=_finding(assertion="occurrence",status=status,txn_ids=["R-1","R-2"],
                   occurrence_basis="contradictory_performance",shared_event_id=None,
                   decisive_fact="정정 적용 여부 확인",missing_item="정정 확인" if status=="insufficient" else None,
                   quotes=[{"file":"e.pdf","page":1,"text":note}])
    out,_,_=check_answer(s,_answer(claim,reviewed=["R-1","R-2"]),last=True)
    assert out and out[0].finding.status==status


@pytest.mark.parametrize("text",["거래일 2034-04-03 / 완료일 미확정", "미완료일 2034-04-03",
                                "not completed 2034-04-03", "완료일 2034-04-03 (예정)"])
def test_unconfirmed_performance_cannot_borrow_a_transaction_date(text):
    from atech_review.contract_review.agent import _completion_witness
    assert not _completion_witness(text,date(2034,4,3))
    assert _completion_witness("완료·수령일 2034-04-03",date(2034,4,3))


def test_other_account_amount_on_same_page_is_not_accepted_as_full_subledger_amount():
    s=session()
    s.seen["T1"]=s.seen["T1"].model_copy(update={"account_name":"외상매출금"})
    s.pages["journal.pdf"]={1:"T1 외상매출금 / 상품매출 600,000원\n대응 원가 / 재고자산 360,000원"}
    claim=_finding(assertion="classification",txn_ids=["T1"],recorded_basis="document",recorded_account="대응 원가",
                   ledger_check=None,calc=calc("full",txn_ids=["T1"]),
                   quotes=[{"file":"journal.pdf","page":1,"text":"대응 원가 / 재고자산 360,000원"}])
    assert check_answer(s,_answer(claim),last=False)[1]
    out,errors,_=check_answer(s,_answer(claim|{"calc":calc("source_amount",source_amount="360000")}),last=False)
    assert not errors and out[0].calcs[-1].result==360000
    s.pages["journal.pdf"][1]+="\n다른 대상 추정액 910,000원"
    assert "910,000" not in _scope(s,[Quote(file_name="journal.pdf",page=1,text="대응 원가 / 재고자산 360,000원")],["T2"])


def test_fragment_quote_cannot_invent_a_short_zero_or_rate():
    from atech_review.contract_review.source_text import source_quote
    pages={1:"대상거래처\n충당금 기장액\n731원"}
    assert source_quote("대상거래처 / 충당금 기장액 / 0",pages,1) is None
    assert source_quote("대상거래처 / 충당금 기장액 / 731원",pages,1)==pages[1]


def test_rate_is_an_exact_numeric_token_not_a_substring():
    from atech_review.contract_review.source_text import has_rate
    assert has_rate("할인율3.00%",.03) and has_rate("기준0.3000",.3)
    assert not has_rate("확률110%",.1) and not has_rate("확률0.15",.1)


def test_partial_verification_preserves_completed_primary_and_separate_review():
    s=session()
    fs=[Finding(assertion="classification",status="issue",finding_id=f"F{k}",txn_ids=["T1"],summary="분개") for k in [1,2]]
    adjs=[Adjustment(calc_id="A1",finding_id="F1",review_id=s.unit.review_id,assertion="classification",txn_ids=["T1"],
                     status="done",amount=600000,steps=[Step(name="합계",operation="sum_transactions",txn_ids=["T1"],result=600000,final=True)]),
          Adjustment(calc_id="A2",finding_id="F2",review_id=s.unit.review_id,assertion="classification",txn_ids=["T1"],status="review",formula="근거 부족")]
    r=ContractReviewResult(reviews=[BundleReview(review_id=s.unit.review_id,counterparty_names=["상대"],txn_ids=["T1"],findings=fs)],adjustments=adjs)
    routed=route(s.unit.txns,r,s.closing,lambda f,p:None)
    assert len(routed.human)==1 and len(routed.packages)==1
    p=routed.packages[0]
    assert len(p.case.findings)==1 and p.calculation.status=="Completed"
    assert [c.status for c in p.calculation.results]==["Completed"]
    assert len(routed.human[0]["findings"])==1
    assert "근거 부족" in routed.human[0]["reason"]


@pytest.mark.parametrize("amount,entry,valid",[(731,"업무비 / 취득자산",False),(731,"취득자산 / 업무비",True),
                                            (-731,"업무비 / 취득자산",True),(-731,"취득자산 / 업무비",False)])
def test_reclassification_reverses_the_actual_expense_ledger_account(amount,entry,valid):
    from atech_review.contract_review.agent import _classification_direction
    s=session()
    s.seen["T1"]=s.seen["T1"].model_copy(update={"ledger":"AP","account_name":"업무비","amount":amount})
    claim=_finding(assertion="classification",txn_ids=["T1"],recorded_account="업무비",main_entry=entry,
                   calc=calc("full",txn_ids=["T1"]))
    assert bool(_classification_direction(s,claim,["T1"])) != valid
    assert _classification_direction(s,claim|{"recorded_account":"다른 장부 계정"},["T1"]) is None


def test_value_sources_accept_period_dates_found_in_the_row():
    """기간 안분의 계약 기간 날짜도 계산 입력이다. 숫자가 아니라고 거절하지 않고 행에 있는지만 본다."""
    from atech_review.contract_review.agent import _value_sources

    txns = [txn("P-1", 48_000_000, date(2034, 10, 1))]
    text = "유지보수 계약 기간 2034-10-01 ~ 2035-09-30, 연간 대금 48,000,000원"
    s = Session(unit(txns), txns, date(2034, 12, 31), {"c.pdf": {1: text}}, seen={t.txn_id: t for t in txns})
    row = lambda value: {"value": value, "file": "c.pdf", "page": 1, "text": text}
    found, problems = _value_sources(s, [row("2034-10-01"), row("2035-09-30"), row("48000000")], ["P-1"])
    assert not problems and len(found) == 3
    _, problems = _value_sources(s, [row("2034-11-01")], ["P-1"])  # 행에 없는 날짜는 여전히 거절
    assert problems and "그 값이 적힌 행이 아님" in problems[0]
    _, problems = _value_sources(s, [row("9개월")], ["P-1"])
    assert problems and "숫자나 YYYY-MM-DD 날짜가 아님" in problems[0]


def test_value_sources_accept_general_policy_rows_but_not_other_parties_rows():
    """회계정책 문서는 모든 거래에 적용된다. 대상이 적히지 않은 정책 행은 인정하고, 다른 거래처 행은 거절한다."""
    from atech_review.contract_review.agent import _value_sources

    own, other = txn("S-1", 210_000_000, party="거래처A"), txn("S-2", 360_000_000, party="주식회사 다온오토메이션")
    policy = ("회계정책 및 제출자료 범위\n"
              "감가상각 정책\n본사 증설 전원설비: 잔존가치 0, 내용연수 5년, 정액법.\n"
              "매출원가 기록\nASM-240은 거래별 공급가액의 60%를 식별된 실제 취득·제조원가로 설정.\n"
              "선수금\n다온오토메이션 선급금 순액 108,000,000원은 선수금에 별도 보유.")
    shared = "S-2 / 주식회사 다온오토메이션 매출원가 / 재고자산 216,000,000"
    pages = {"pol.pdf": {1: policy}, "gl.pdf": {1: shared}}
    make = lambda: Session(unit([own]), [own, other], date(2026, 12, 31), dict(pages), seen={"S-1": own},
                           shared_files={"pol.pdf", "gl.pdf"}, policy_files={"pol.pdf"})
    row = lambda value, file, text: {"value": value, "file": file, "page": 1, "text": text}

    found, problems = _value_sources(make(), [
        row("0.6", "pol.pdf", "ASM-240은 거래별 공급가액의 60%를 식별된 실제 취득·제조원가로 설정."),
        row("5", "pol.pdf", "본사 증설 전원설비: 잔존가치 0, 내용연수 5년, 정액법.")], ["S-1"])
    assert not problems and len(found) == 2  # 대상이 적히지 않은 전사 정책 행
    _, problems = _value_sources(make(), [
        row("108000000", "pol.pdf", "다온오토메이션 선급금 순액 108,000,000원은 선수금에 별도 보유.")], ["S-1"])
    assert problems and "다른 거래처·계약" in problems[0]  # 정책 문서여도 다른 거래처 행은 빌리지 않는다
    _, problems = _value_sources(make(), [row("216000000", "gl.pdf", shared)], ["S-1"])
    assert problems and "머리글" in problems[0]  # 거래처별 공유 문서는 기존 규칙 그대로


def test_derived_values_get_a_steps_hint_and_elapsed_share_is_computed_from_source_values():
    """원문에 없는 계산값(경과 개월 수 등)은 단계로 만들라고 알려 준다. 경과분은 subtract(금액, prorate)로 계산된다."""
    from atech_review.contract_review.agent import _value_sources, amount_of, run_calc
    from test_bundle_agent import calc, step

    asset = txn("P-1", 96_000_000, date(2026, 12, 1))
    text = "본사 증설 전원설비 96,000,000원. 사용가능일 2026-12-01, 내용연수 5년(2026-12-01~2031-11-30), 정액법."
    make = lambda: Session(unit([asset]), [asset], date(2026, 12, 31), {"c.pdf": {1: text}}, seen={"P-1": asset})

    with pytest.raises(ValueError) as caught:  # 경과 1개월·월 상각액을 숫자로 적음
        run_calc(make(), calc("steps", steps=[step("multiply", factors=["1600000", "1"])]))
    assert "계산으로 얻은 값이면 숫자로 적지 말고" in str(caught.value)

    elapsed = calc("steps", steps=[
        step("prorate", amount="96000000", period_from="2026-12-01", period_to="2031-11-30"),
        step("subtract", a="96000000", b="#1")])
    assert amount_of(run_calc(make(), elapsed)) == 1_600_000  # 96,000,000 × 1/60

    _, problems = _value_sources(make(), [{"value": "1600000", "file": "c.pdf", "page": 1, "text": text}], ["P-1"])
    assert problems and "원문 어디에도 없는 값" in problems[0]


def test_same_memo_is_not_a_shared_event_so_separate_vouchers_drop_duplicate_suspicion():
    """두 전표에 똑같이 적힌 적요("1월 운반비 정산")는 같은 기초 사건의 식별자가 아니다. 전표마다 별도 완료일이 있으면
    중복 의심을 철회한다. 작업번호 같은 원문 코드가 두 전표에 함께 있을 때만 중복 근거로 인정한다."""
    from atech_review.contract_review.agent import _event_identifier

    a = Transaction(txn_id="R-1", ledger="AP", date=date(2034, 1, 8), counterparty_code="C", counterparty_name="거래처A",
                    amount=1_200_000, memo="1월 운반비 정산", source=txn("x", 1).source)
    assert not _event_identifier("1월 운반비 정산", [a])
    assert not _event_identifier("운반비 정산", [a])
    assert _event_identifier("작업 J-98", [a]) and _event_identifier("INV-2034-001", [a])


def test_shared_statement_is_trimmed_to_the_units_rows_but_kept_when_not_splittable():
    """여러 거래처가 섞인 공유 문서는 이 묶음의 행만 남긴다 (머리글 유지, 표지 없는 줄은 앞 행에 붙음)."""
    from atech_review.contract_review.agent import _row_markers, unit_view

    t1, t2 = txn("S-1", 360, date(2034, 12, 28), party="주식회사 다온"), txn("S-2", 96, date(2034, 12, 1), party="새롬전력")
    text = ("관련 계정 전표 및 마감확인\n상대방 / 관련 내용\nS-1 / 주식회사 다온\n매출채권 / 매출\n360\n"
            "새롬전력 / 본사 UPS\n수선비 / 미지급금\n96\n본사 UPS 증설 / 당기 추가기록\n유형자산 반영\n0")
    markers = _row_markers([t1, t2])
    view = unit_view({1: text}, {"새롬전력"}, markers)[1]
    assert "관련 계정 전표 및 마감확인" in view and "본사 UPS 증설" in view and "S-1" not in view and "360" not in view
    assert "S-1 / 주식회사 다온" in unit_view({1: text}, {"주식회사 다온"}, markers)[1]
    assert unit_view({1: "S-1 / 주식회사 다온\n360"}, {"주식회사 다온"}, markers) is None  # 거래처가 하나뿐
    assert unit_view({1: text}, {"다른거래처"}, markers) is None  # 이 묶음의 행이 없으면 자르지 않는다


def test_allocate_parts_sums_item_prices_so_no_unsourced_total_is_needed():
    """원문에 항목별 독립판매가격만 있으면 allocate_parts로 배분한다. 합계(300,000,000)는 코드가 더하므로 출처가 필요 없고,
    4번 재검산용 기록은 기존 allocate 형식 [총대가, 해당 가격, 합계]로 남는다."""
    from atech_review.contract_review.agent import amount_of, run_calc
    from test_bundle_agent import calc, step

    sale = txn("B-1", 240_000_000, date(2026, 12, 1))
    text = "구축 독립판매가격 180,000,000원, 연간 지원 독립판매가격 120,000,000원. 지원 기간 2026-12-01~2027-11-30."
    make = lambda: Session(unit([sale]), [sale], date(2026, 12, 31), {"c.pdf": {1: text}}, seen={"B-1": sale})

    with pytest.raises(ValueError) as caught:  # 합계를 숫자로 적으면 출처가 없다
        run_calc(make(), calc("steps", steps=[step("allocate", factors=["240000000", "120000000", "300000000"])]))
    assert "allocate_parts" in str(caught.value)

    calcs = run_calc(make(), calc("steps", steps=[
        step("allocate_parts", factors=["240000000", "120000000", "180000000"]),
        step("prorate", amount="#1", period_from="2026-12-01", period_to="2027-11-30")]))
    assert calcs[0].result == 96_000_000 and amount_of(calcs) == 88_000_000  # 지원 배분액, 결산일 후 11개월 이연
    assert calcs[0].steps[0].operation == "allocate" and calcs[0].steps[0].inputs["factors"][2] == "300000000"
    with pytest.raises(ValueError):
        run_calc(make(), calc("steps", steps=[step("allocate_parts", factors=["240000000", "120000000"])]))


def test_stated_amount_that_the_calculation_cannot_explain_is_a_conflict():
    """기준상 처리에 적은 금액(88,000,000)이 계산 결과(132,000,000)와 다르고 입력·중간 결과로도 설명되지 않으면 확정하지 않는다.
    거래 총액·입력값처럼 계산으로 설명되는 금액이 함께 적힌 것은 어긋남이 아니다."""
    from atech_review.contract_review.agent import _stated_amount_conflict, run_calc
    from test_bundle_agent import calc, step

    sale = txn("B-1", 240_000_000, date(2026, 12, 1))
    text = "구축 독립판매가격 180,000,000원, 연간 지원 독립판매가격 120,000,000원. 지원 기간 2026-12-01~2027-11-30."
    s = Session(unit([sale]), [sale], date(2026, 12, 31), {"c.pdf": {1: text}}, seen={"B-1": sale})
    wrong = run_calc(s, calc("steps", steps=[  # 배분할 항목을 구축으로 잘못 넣음
        step("allocate_parts", factors=["240000000", "180000000", "120000000"]),
        step("prorate", amount="#1", period_from="2026-12-01", period_to="2027-11-30")]))
    stated = "구축 대가와 1개월 지원분만 매출로, 나머지 지원 대가 88,000,000원은 계약부채로 이연한다 (총 240,000,000원)."
    assert "88,000,000" in _stated_amount_conflict(stated, wrong, ["B-1"], s)
    right = run_calc(s, calc("steps", steps=[
        step("allocate_parts", factors=["240000000", "120000000", "180000000"]),
        step("prorate", amount="#1", period_from="2026-12-01", period_to="2027-11-30")]))
    assert _stated_amount_conflict(stated, right, ["B-1"], s) is None
    assert _stated_amount_conflict("지원 대가 96,000,000원 중 결산일 후 몫을 이연", right, ["B-1"], s) is None  # 중간 결과
    assert _stated_amount_conflict("계약부채로 이연한다", wrong, ["B-1"], s) is None  # 금액을 적지 않음
    assert _stated_amount_conflict("지원 대가 약 90,000,000원을 이연한다", right, ["B-1"], s) is None  # 88M의 어림 (5% 이내)
    assert "88,000,000" in _stated_amount_conflict(stated, wrong, ["B-1"], s)  # 132M과 88M은 어림이 아니다


def test_ledger_check_that_only_finds_the_units_own_base_sales_asks_to_narrow():
    """장려금 누락(완전성)의 원장 확인 조건이 거래처·계약번호뿐이라 기준 매출이 그대로 걸리면, 반증이 아니라 조건을 좁히라고 다시 묻는다."""
    sales = [txn("S-1", 600_000), txn("S-2", 700_000)]
    s = Session(unit(sales), list(sales), date(2026, 12, 31), {"c.pdf": {1: "연간 실적 1,000,000원 초과 시 전체 실적의 3% 장려금 지급"}},
                seen={t.txn_id: t for t in sales})
    claim = _finding(assertion="completeness", txn_ids=[], calc=calc("rate_of", txn_ids=["S-1", "S-2"], rate="0.03"),
                     ledger_check={"ledger": "AR", "counterparty": "거래처A", "contract_no": None, "date_from": None,
                                   "date_to": None, "amount_min": None, "amount_max": None, "quantity": None,
                                   "item_contains": None, "account_contains": None, "memo_contains": None},
                     quotes=[{"file": "c.pdf", "page": 1, "text": "연간 실적 1,000,000원 초과 시 전체 실적의 3% 장려금 지급"}])
    errors = check_answer(s, _answer(claim, reviewed=["S-1", "S-2"]), last=False)[1]
    assert errors and "이 묶음의 거래 2건" in errors[0] and "memo_contains" in errors[0]


def test_steps_that_use_hash1_as_the_transaction_total_get_the_total_step_prepended():
    """모델이 steps의 1단계에서 #1을 "거래 합계"로 쓰고 다음 단계가 #2를 참조하면, 거래 합계 단계를 앞에 넣어 계산한다."""
    from atech_review.contract_review.agent import amount_of, run_calc
    from test_bundle_agent import calc, step

    sale = txn("B-1", 240_000_000, date(2026, 12, 1))
    text = "구축 독립판매가격 180,000,000원, 연간 지원 독립판매가격 120,000,000원. 지원 기간 2026-12-01~2027-11-30."
    s = Session(unit([sale]), [sale], date(2026, 12, 31), {"c.pdf": {1: text}}, seen={"B-1": sale})
    shifted = calc("steps", txn_ids=["B-1"], steps=[
        step("allocate_parts", factors=["#1", "120000000", "180000000"]),
        step("prorate", amount="#2", period_from="2026-12-01", period_to="2027-11-30")])
    assert amount_of(run_calc(s, shifted)) == 88_000_000
    mixed = calc("steps", txn_ids=["B-1"], steps=[  # 합계 단계를 직접 두고 번호를 섞어 쓴 답은 밀지 않는다
        step("allocate_parts", factors=["#1", "120000000", "180000000"]), step("sum_transactions", txn_ids=["B-1"]),
        step("prorate", amount="#3", period_from="2026-12-01", period_to="2027-11-30")])
    with pytest.raises(ValueError):
        run_calc(s, mixed)
    cyclic = calc("steps", txn_ids=["B-1"], steps=[step("add", factors=["#2", "1000"]), step("add", factors=["#3", "1000"])])
    with pytest.raises(ValueError):  # 앞에 넣어도 맞지 않는 참조는 그대로 오류
        run_calc(s, cyclic)


def test_secondary_entry_account_is_found_in_the_units_closing_rows():
    """원장에 계정 열이 없을 때, 이 묶음의 행만 남긴 마감확인 문서에서 같은 전표번호와 계정이 함께 적힌 행을 기장 근거로 쓴다."""
    from atech_review.contract_review.agent import _account_bases

    sale = txn("S-8", 210_000_000, date(2026, 12, 29))
    closing = ("관련 계정 전표 및 마감확인\nS-8 / 거래처A\n매출채권 / 매출\n210,000,000\n"
               "S-8 / 재고 출고\n매출원가 / 재고자산\n126,000,000")
    s = Session(unit([sale]), [sale], date(2026, 12, 31), {"gl.pdf": {1: closing}}, seen={"S-8": sale},
                unit_view_files={"gl.pdf"})
    bases, problem = _account_bases(s, {"recorded_accounts": ["매출원가"], "quotes": []}, ["S-8"])
    assert problem is None and bases[0].basis == "document" and "126,000,000" in bases[0].evidence[0].text
    s.unit_view_files = set()  # 공유 문서를 이 묶음의 행으로 자르지 않았으면 기존처럼 원장 행으로만 본다
    bases, _ = _account_bases(s, {"recorded_accounts": ["매출원가"], "quotes": []}, ["S-8"])
    assert bases[0].basis == "ledger_role"
