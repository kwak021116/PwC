"""검증 경계의 일관성: 자기상쇄 분개, 0원·계산 불가, 기록 부재에 기댄 조건 위반, 확인된 별도 이행, 호출 실패.

실제 평가 자료의 이름·번호·금액을 쓰지 않는다. 여러 계정·금액·날짜로 같은 규칙을 확인한다.
"""
from datetime import date

import pytest
from test_bundle_agent import _answer, _finding, calc, session, txn, unit
from test_followup_review import receipts

from atech_review.config import load_yaml
from atech_review.contract_review.agent import Session, check_answer, review_bundle
from atech_review.matching_schema import MatchingResult


def booked_claim(s, account, amount, debit, credit):
    s.seen["T1"] = s.seen["T1"].model_copy(update={"account_name": account, "amount": amount})
    s.pages["d.pdf"] = {1: f"T1 {account} {amount:,}원 기장"}
    return _finding(txn_ids=["T1"], assertion="classification", ledger_check=None, recorded_basis="ledger",
                    recorded_account=account, recorded_accounts=[account], treatment_relation="different",
                    journal_entry={"debit": debit, "credit": credit}, main_entry=None,
                    expected=f"{account}로 인식", recorded=f"{account}로 기록", calc=calc("full", txn_ids=["T1"]),
                    quotes=[{"file": "d.pdf", "page": 1, "text": s.pages["d.pdf"][1]}])


@pytest.mark.parametrize("account,amount", [("시험비용계정", 410_000), ("다른비용", 1_230_000), ("수익계정", 77_000)])
def test_self_cancelling_entry_is_reported_as_content_contradiction_not_format(account, amount):
    s = session()
    claim = booked_claim(s, account, amount, account, account)
    _, errors, _ = check_answer(s, _answer(claim, reviewed=["T1", "T2", "T3"]), last=False)
    assert errors and "장부가 바뀌지 않음" in errors[0] and account in errors[0]
    out, _, notes = check_answer(s, _answer(claim, reviewed=["T1", "T2", "T3"]), last=True)
    # 끝까지 유지하면 자동 정상 처리하지 않고 회계사 확인으로 남긴다 (기존 경계).
    assert out[0].finding.status == "issue" and out[0].amount_error and not out[0].calcs
    s = session()
    other = booked_claim(s, account, amount, "다른자산", account)  # 실제로 계정을 옮기는 분개는 그대로 통과
    assert not check_answer(s, _answer(other), last=False)[1]


@pytest.mark.parametrize("evidence,expect_insufficient", [("absence_of_record", True), ("direct_statement", False),
                                                          (None, False)])
def test_violation_inferred_only_from_missing_record_is_unknown(evidence, expect_insufficient):
    s = session()
    claim = _finding(condition_assessment="violated", condition_evidence=evidence,
                     decisive_fact="결산일까지 조건 충족 여부", missing_item="충족 확인 자료")
    retry = check_answer(s, _answer(claim), last=False)[1]
    assert bool(retry) == expect_insufficient
    out, _, _ = check_answer(s, _answer(claim), last=True)
    assert (out[0].finding.status == "insufficient") == expect_insufficient
    assert out[0].finding.condition_evidence == evidence


@pytest.mark.parametrize("raw", [None, "0"])
def test_zero_or_uncomputable_correction_asks_to_reconsider_the_error(raw):
    s = session()
    if raw is None:
        claim = _finding(calc=calc("none"))
    else:
        claim = _finding(calc=calc("steps", steps=[{"op": "source_value", "txn_ids": [], "factors": [], "a": raw,
                                                     "b": None, "amount": None, "period_from": None,
                                                     "period_to": None}]))
        s.pages["r.pdf"] = {1: "미경과 잔여 대가 0원"}
        claim["quotes"] = [*claim["quotes"], {"file": "r.pdf", "page": 1, "text": "미경과 잔여 대가 0원"}]
    errors = check_answer(s, _answer(claim), last=False)[1]
    assert errors and ("철회" in errors[0] or "오류가 아니" in errors[0])


@pytest.mark.parametrize("amount,days", [(731, (3, 19)), (52_000, (5, 27))])
def test_confirmed_separate_performance_removes_missing_performance_doubt_like_duplicate_doubt(amount, days):
    txns = [txn("P-1", amount, date(2035, 6, days[0])), txn("P-2", amount, date(2035, 6, days[1]))]
    text = "\n".join(f"{t.txn_id} 거래처A 공급가액 {amount:,}원 완료·수령일 {t.date.isoformat()}" for t in txns)
    s = Session(unit(txns), txns, date(2035, 12, 31), {"e.pdf": {1: text}}, seen={t.txn_id: t for t in txns})
    claim = _finding(assertion="occurrence", status="insufficient", txn_ids=["P-1", "P-2"],
                     occurrence_basis="missing_performance_fact", decisive_fact="별개 작업인지 확인",
                     missing_item="작업별 명세", quotes=[{"file": "e.pdf", "page": 1, "text": text.splitlines()[0]}])
    reviewed = ["P-1", "P-2"]
    assert check_answer(s, _answer(claim, reviewed=reviewed), last=False)[1]
    out, _, notes = check_answer(s, _answer(claim, reviewed=reviewed), last=True)
    assert not out and any("이행 자료 부족 제외" in n for n in notes)


def test_missing_second_record_keeps_the_data_request():
    s, text = receipts(missing_second=True)
    claim = _finding(assertion="occurrence", status="insufficient", txn_ids=["R-1", "R-2"],
                     occurrence_basis="missing_performance_fact", decisive_fact="두 번째 이행 확인",
                     missing_item="이행 명세", quotes=[{"file": "e.pdf", "page": 1, "text": text}])
    out, _, _ = check_answer(s, _answer(claim, reviewed=["R-1", "R-2"]), last=True)
    assert out and out[0].finding.status == "insufficient"


def _run(s, ask):
    cfg = load_yaml("contract_review.yaml")
    s.unit.evidence_files.append("c.pdf")
    return review_bundle(s.unit, s.ledger, MatchingResult(bundles=[], total_transactions=0), s.closing, cfg, ask,
                         {**s.pages}, [])


class _Bad(Exception):
    pass


def test_failed_reask_keeps_the_previous_answer_under_final_verification():
    s = session()
    calls = iter([("answer", _answer(_finding(calc=calc("none")))), ("raise", _Bad("request rejected x"))])

    def ask(*args):
        kind, value = next(calls)
        if kind == "raise":
            raise value
        return value, 0.0

    findings, adjs, human, notes, _, n = _run(s, ask)
    assert human is None and n == 1
    assert findings and findings[0].status == "issue" and adjs[0].status == "review"
    assert any("재질문 호출 실패" in x and "_Bad" in x for x in notes)


def test_first_call_failure_retries_once_then_reports_the_cause():
    s = session()
    seen = []

    def ask(*args):
        seen.append(1)
        raise _Bad("invalid request detail")

    findings, _, human, _, _, _ = _run(s, ask)
    assert not findings and len(seen) == 2 and "_Bad: invalid request detail" in human

    def flaky(*args, state={"n": 0}):
        state["n"] += 1
        if state["n"] == 1:
            raise _Bad("once")
        return _answer(), 0.0

    assert _run(session(), flaky)[2] is None


class _Refused(Exception):
    code = "invalid_prompt"


def test_prompt_refusal_is_resent_up_to_three_times_and_reported_as_not_a_judgment(monkeypatch):
    from atech_review.contract_review import agent

    waits = []
    monkeypatch.setattr(agent.time, "sleep", waits.append)  # 거절 뒤 기다림 (실제로 기다리지 않게)
    seen = []

    def refuse(*args):
        seen.append(1)
        raise _Refused("Error code: 400 - flagged as potentially violating usage policy")

    findings, _, human, _, _, _ = _run(session(), refuse)
    assert not findings and len(seen) == 4  # 처음 1회 + 거절 재시도 3회 (일반 재시도는 더하지 않음)
    assert "프롬프트 검사 거절, 판단 아님" in human
    assert waits == [5, 5, 5]  # 다시 보낼 때마다 5초 기다림 (마지막 거절 뒤에는 기다리지 않음)

    calls = []

    def refused_twice(*args):
        calls.append(1)
        if len(calls) <= 2:
            raise _Refused("flagged")
        return _answer(), 0.0

    assert _run(session(), refused_twice)[2] is None  # 일반 실패(1회 재시도)였다면 사람에게 넘어갔을 경우
