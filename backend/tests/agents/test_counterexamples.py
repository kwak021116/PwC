"""거래순환 Screening 반례 테스트 — 규칙 목록에 없는 유형을 원장에 심어도 잡히는지 확인한다.

각 반례는 기존 규칙이 놓치던 경우를 원장에 직접 만들어 넣는다. 정답 파일은 쓰지 않는다.
"""

from datetime import timedelta

import pytest

from atech_review.cycle_screening import load_config, run_cycle_screening
from atech_review.cycle_screening.models import RiskAssessment, Signal, UnitDecision
from atech_review.cycle_screening.procedures import expense_signals, revenue_signals
from atech_review.cycle_screening.risk import assess_risk
from atech_review.cycle_screening.route import apply_rarity, build_units, key_item_net
from atech_review.facts import LedgerIndex, build_context


@pytest.fixture(scope="module")
def cfg():
    return load_config()


def _index(d, closing):
    return LedgerIndex(d, build_context(d, closing))


def _run(d, settings, cfg):
    result, _, _ = run_cycle_screening(d, settings["closing_date"], cfg, llm=None)
    return result, {t for c in result.cases for t in c.txn_ids}


def _new_sale(base, txn_id, **update):
    return base.model_copy(update={"txn_id": txn_id, **update})


def test_ce1_existing_customer_sale_below_key_item_is_sampled(data, settings, cfg):
    """반례 1: 기존 거래처의 수행중요성 미만 결산 직전 매출 (원장상 정상, 서류에만 문제).

    사유 코드로는 안 잡히지만 표본 간격(수행중요성 / 신뢰계수) 이상이면 금액단위 표본에 반드시 뽑힌다.
    """
    risk = assess_risk(data, settings["closing_date"], cfg)
    perf = risk.materiality.performance
    base = max(data.sales, key=lambda t: t.date)
    amount = int(perf * 0.5)  # 수행중요성 미만, 표본 간격(수행중요성 / 2.31 또는 3.0) 이상
    closing = settings["closing_date"]
    sale = _new_sale(base, "CE1-1", date=closing - timedelta(days=11), ship_date=closing - timedelta(days=3),
                     amount=amount, memo=base.memo, item_name=base.item_name, quantity=None, unit_price=None)
    d = data.model_copy(update={"sales": data.sales + [sale]})
    result, in_cases = _run(d, settings, cfg)
    assert "CE1-1" in in_cases
    # 원장마다 표본을 뽑았거나(간격 ≤ 수행중요성), 발췌본이라 뽑지 않았다는 기록이 남아야 한다
    sample = [x for x in result.diagnostics["signals"] if x.get("type") == "residual_sample"]
    skipped = [x for x in result.diagnostics["signals"] if x.get("type") == "residual_sample_skipped"]
    assert sample or skipped
    assert all(x["interval"] <= perf for x in sample)
    assert all(x["reason"] == "population_incomplete" for x in skipped)


def test_ce2_systematic_closing_quarter_shift_survives_rarity(data, index, cfg):
    """반례 2: 4분기부터 모든 고객에게 잘못된 단가표 → 이상 신호가 흔해져도 결산 분기에 몰리면 XS-2로 남는다."""
    closing = index.closing
    q_start = closing - timedelta(days=cfg["rarity"]["systematic_shift"]["window_days"] - 1)
    q4 = [t for t in data.sales if t.date >= q_start]
    rest = [t for t in data.sales if t.date < q_start][:2]
    signals = [Signal(code="RA-1", cycle="revenue_collection", assertion="accuracy", effect="llm", ledger="AR",
                      counterparty_code=t.counterparty_code, txn_ids=[t.txn_id], fact="단가 이탈") for t in q4 + rest]
    kept, diagnostics = apply_rarity(signals, index, cfg["rarity"]["max_share"], tuple(cfg["rarity"]["effects"]),
                                     cfg["rarity"]["systematic_shift"])
    xs2 = {t for s in kept if s.code == "XS-2" for t in s.txn_ids}
    assert xs2 == {t.txn_id for t in q4}
    assert all(s.effect == "include" for s in kept if s.code == "XS-2")
    assert any(x["type"] == "systematic_shift" for x in diagnostics)
    # 결산 분기에 몰리지 않은 흔한 신호는 여전히 진단으로 낮춘다
    spread = [Signal(code="RA-1", cycle="revenue_collection", assertion="accuracy", effect="llm", ledger="AR",
                     counterparty_code=t.counterparty_code, txn_ids=[t.txn_id], fact="단가 이탈")
              for t in data.sales[::2]]
    kept, _ = apply_rarity(spread, index, cfg["rarity"]["max_share"], tuple(cfg["rarity"]["effects"]),
                           cfg["rarity"]["systematic_shift"])
    assert not kept


def test_ce4_split_sales_below_key_item_are_aggregated(data, settings, cfg):
    """반례 4: 수행중요성 아래로 나눈 결산 직전 매출 3건 → 거래처 합계로 RC-1."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    closing = settings["closing_date"]
    base = data.sales[0]
    split = [_new_sale(base, f"CE4-{i}", counterparty_code="CE4", counterparty_name="분할거래처",
                       date=closing - timedelta(days=i), ship_date=closing - timedelta(days=i),
                       amount=int(risk.materiality.performance * 0.4), quantity=None, unit_price=None)
             for i in range(3)]
    d = data.model_copy(update={"sales": data.sales + split})
    signals, _ = revenue_signals(d, _index(d, closing), risk, cfg)
    rc1 = {t for s in signals if s.code == "RC-1" and s.counterparty_code == "CE4" for t in s.txn_ids}
    assert rc1 == {t.txn_id for t in split}


def test_ce4_split_expenses_below_key_item_are_netted(data, settings, cfg):
    """반례 4 (비용): 한 거래처에 7일 안에 나눠 지급한 비용 → 안전망이 합계로 잡는다."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    base = data.expenses[0]
    split = [base.model_copy(update={"txn_id": f"CE4E-{i}", "counterparty_code": "CE4E",
                                     "counterparty_name": "분할용역",
                                     "date": base.date + timedelta(days=i * 2),
                                     "amount": int(risk.materiality.performance * 0.4)}) for i in range(3)]
    d = data.model_copy(update={"expenses": data.expenses + split})
    idx = _index(d, settings["closing_date"])
    units, decisions = key_item_net({}, {}, idx, risk, cfg)
    netted = {t for u in units.values() if u.counterparty_code == "CE4E" for t in u.txn_ids}
    assert netted == {t.txn_id for t in split}


def test_ce5_related_party_name_variants(data, settings, cfg):
    """반례 5: 법인 표기만 다른 같은 회사는 XC-4, 이름이 서로를 포함하면 XC-6(상향)."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    sale = data.sales[0]
    exp = data.expenses[0]
    d = data.model_copy(update={
        "sales": data.sales + [_new_sale(sale, "CE5-S1", counterparty_code="CE5A", counterparty_name="가온테크(주)"),
                               _new_sale(sale, "CE5-S2", counterparty_code="CE5B", counterparty_name="누리솔루션")],
        "expenses": data.expenses + [
            exp.model_copy(update={"txn_id": "CE5-E1", "counterparty_code": "CE5V",
                                   "counterparty_name": "주식회사 가온테크"}),
            exp.model_copy(update={"txn_id": "CE5-E2", "counterparty_code": "CE5W",
                                   "counterparty_name": "누리솔루션홀딩스"}),
        ]})
    signals, _ = revenue_signals(d, _index(d, settings["closing_date"]), risk, cfg)
    by = {(s.code, s.counterparty_code) for s in signals}
    assert ("XC-4", "CE5A") in by
    assert ("XC-6", "CE5B") in by


def test_ce6_llm_excluded_unit_stays_in_sampling_population(data, settings, cfg, index):
    """반례 6: LLM이 (엉뚱한 질문에 맞게 답해) 제외한 단위도 표본 모집단에 남는다."""
    from atech_review.cycle_screening.sampling import residual_sample

    risk = assess_risk(data, settings["closing_date"], cfg)
    factor = cfg["sampling"]["reliability_factors"][cfg["sampling"]["confidence"]]
    interval = risk.materiality.performance / factor
    candidates = [t for t in data.sales + data.expenses if t.amount >= interval]
    target = candidates[0]
    cycle = "revenue_collection" if target.ledger == "AR" else "acquisition_payment"
    units = build_units([Signal(code="X", cycle=cycle, assertion="occurrence", effect="llm", ledger=target.ledger,
                                counterparty_code=target.counterparty_code, txn_ids=[target.txn_id], fact="정기")],
                        index)
    excluded = {uid: UnitDecision(unit_id=uid, outcome="exclude", decided_by="AI", reason="정상") for uid in units}
    new_units, _, _ = residual_sample(units, excluded, index, risk, cfg, set(), [])
    sampled = {t for uid, u in new_units.items() if uid not in units for t in u.txn_ids}
    assert target.txn_id in sampled  # 간격 이상 전표는 반드시 뽑힌다


def test_ce7_duplicate_billing_to_regular_customer(data, settings, cfg):
    """반례 7: 정기 고객에게 같은 품목·금액을 이틀 뒤 다시 청구 → RA-5 (계약조건 가설과 별개의 발생 주장)."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    base = max(data.sales, key=lambda t: len([o for o in data.sales if o.counterparty_code == t.counterparty_code]))
    dup = _new_sale(base, "CE7-1", date=base.date + timedelta(days=2))
    d = data.model_copy(update={"sales": data.sales + [dup]})
    signals, _ = revenue_signals(d, _index(d, settings["closing_date"]), risk, cfg)
    ra5 = [s for s in signals if s.code == "RA-5"]
    assert ra5 and {base.txn_id, "CE7-1"} <= set(ra5[0].txn_ids)
    assert ra5[0].assertion == "occurrence"


def test_ce8_missing_column_raises_sampling_confidence(data, settings, cfg):
    """반례 8: 출고일 열이 없으면 기간귀속 절차 일부가 안 돈다 → 그 순환의 표본 신뢰수준을 올린다."""
    no_ship = data.model_copy(update={"sales": [t.model_copy(update={"ship_date": None}) for t in data.sales]})
    result, _ = _run(no_ship, settings, cfg)
    cov = {(r["cycle"], r["assertion"]): r for r in result.diagnostics["coverage"]}
    assert cov[("revenue_collection", "cutoff")]["status"] == "partial"
    ar = [x for x in result.diagnostics["signals"] if x.get("type") == "residual_sample" and x["ledger"] == "AR"]
    if ar:  # 나머지 모집단이 있을 때만 표본이 생긴다
        assert ar[0]["confidence"] == cfg["sampling"]["elevated_confidence"]
        assert ar[0]["high_confidence_reason"] in ("coverage_gap", "elevated")


def test_sampling_is_reproducible_and_bounded(data, settings, cfg):
    first, _ = _run(data, settings, cfg)
    second, _ = _run(data, settings, cfg)
    assert [c.txn_ids for c in first.cases] == [c.txn_ids for c in second.cases]
    risk = RiskAssessment.model_validate(first.diagnostics["risk"])
    for x in first.diagnostics["signals"]:
        if x.get("type") == "residual_sample":
            # 표본 수 ≤ 모집단 금액 / 간격 + 1 (거래 건수가 아니라 금액에 비례)
            assert x["selected"] <= x["population_amount"] / x["interval"] + 1
            assert x["interval"] <= risk.materiality.performance


# ── 2차 반례 (2026-11-08) ─────────────────────────────────────────────
def test_ce9_key_item_inside_scope_only_case_gets_its_own_check(data, settings, cfg, index):
    """반례 9: 정기 거래 고객(RT)의 Case 안에 숨은 개별 중요 항목 → 계약조건 가설만으로 끝나지 않게 XK-1 추가."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    big = next(t for t in data.sales if abs(t.amount) >= risk.materiality.performance)
    units = build_units([Signal(code="RT-2", cycle="revenue_collection", assertion="terms", effect="include",
                                ledger="AR", counterparty_code=big.counterparty_code, txn_ids=[big.txn_id],
                                fact="정기")], index)
    included = {uid: UnitDecision(unit_id=uid, outcome="include", decided_by="Code", reason="범위") for uid in units}
    new_units, _ = key_item_net(units, included, index, risk, cfg)
    assert any(big.txn_id in u.txn_ids and u.signals[0].code == "XK-1" for uid, u in new_units.items()
               if uid not in units)


def test_ce10_credit_note_cannot_shrink_closing_window_total(data, settings, cfg):
    """반례 10: 결산 직전 매출 2건 + 취소(음수) 1건으로 합계를 수행중요성 아래로 → 절댓값 합계로 RC-1, 취소는 RX-5."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    closing = settings["closing_date"]
    perf = risk.materiality.performance
    base = data.sales[0]
    rows = [_new_sale(base, f"CE10-{i}", counterparty_code="CE10", counterparty_name="취소거래처",
                      date=closing - timedelta(days=i), ship_date=closing - timedelta(days=i), amount=amount,
                      quantity=None, unit_price=None, memo=None)
            for i, amount in enumerate((int(perf * 0.6), int(perf * 0.6), -int(perf * 0.5)))]
    assert sum(t.amount for t in rows) < perf
    d = data.model_copy(update={"sales": data.sales + rows})
    signals, _ = revenue_signals(d, _index(d, closing), risk, cfg)
    codes = {(s.code, t) for s in signals if s.counterparty_code == "CE10" for t in s.txn_ids}
    assert {("RC-1", t.txn_id) for t in rows} <= codes
    assert ("RX-5", "CE10-2") in codes


def test_ce11_same_vendor_split_across_codes_is_netted(data, settings, cfg):
    """반례 11: 같은 회사를 코드 두 개로 나눠 각각 수행중요성 미만 지급 → 이름 기준 합산(XK-1), 코드 중복(PX-3)."""
    risk = assess_risk(data, settings["closing_date"], cfg)
    base = data.expenses[0]
    rows = [base.model_copy(update={"txn_id": f"CE11-{i}", "counterparty_code": f"CE11{i}",
                                    "counterparty_name": name, "date": base.date + timedelta(days=i),
                                    "amount": int(risk.materiality.performance * 0.6)})
            for i, name in enumerate(("㈜분산상사", "분산상사 주식회사"))]
    d = data.model_copy(update={"expenses": data.expenses + rows})
    idx = _index(d, settings["closing_date"])
    units, _ = key_item_net({}, {}, idx, risk, cfg)
    netted = {t for u in units.values() for t in u.txn_ids}
    assert {"CE11-0", "CE11-1"} <= netted
    signals, _ = expense_signals(d, idx, risk, cfg)
    assert {s.counterparty_code for s in signals if s.code == "PX-3"} >= {"CE110", "CE111"}


def test_ce12_sampling_start_is_reproducible_but_not_fixed(data, settings, cfg):
    """반례 12: 고정 시작점이면 간격만 알아도 표본을 피할 수 있다 → 모집단 해시로 시작점을 정한다."""
    from atech_review.cycle_screening.sampling import _start_fraction

    sc = cfg["sampling"]
    a = _start_fraction(data.expenses, sc)
    assert a == _start_fraction(list(data.expenses), sc)  # 같은 원장 → 같은 표본
    changed = [data.expenses[0].model_copy(update={"amount": data.expenses[0].amount + 1})] + data.expenses[1:]
    assert a != _start_fraction(changed, sc)  # 원장이 바뀌면 시작점도 바뀜
    assert 0 <= a < 1


def test_ce13_skipped_llm_signals_count_as_coverage_gap(data, settings, cfg):
    """반례 13: LLM 키 없음·예산 소진으로 문구 신호가 조용히 빠짐 → 커버리지에 수행 불가로 드러내고 표본을 늘린다."""
    result, _ = _run(data, settings, cfg)  # llm=None
    cov = {(r["cycle"], r["assertion"]): r for r in result.diagnostics["coverage"]}
    assert "RX-4" in cov[("revenue_collection", "cutoff")]["not_run"]
    assert "PP-2" in cov[("acquisition_payment", "cutoff")]["not_run"]
    for x in result.diagnostics["signals"]:
        if x.get("type") == "residual_sample":
            assert x["confidence"] == cfg["sampling"]["elevated_confidence"]
