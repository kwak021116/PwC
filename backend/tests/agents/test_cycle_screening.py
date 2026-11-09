"""거래순환 Screening (LangGraph). LLM을 호출하지 않는다 (LLM 판정은 가짜 LLM으로 대신한다).

특정 거래처·금액을 쓰지 않고, 원장에서 조건에 맞는 거래처를 찾아 규칙을 확인한다.
"""

import re
import statistics
from datetime import timedelta

import pytest

from atech_review.claims import verify_claim
from atech_review.cycle_screening import load_config, run_cycle_screening
from atech_review.cycle_screening.models import LLMCall, Materiality, RiskAssessment, Signal
from atech_review.cycle_screening.risk import assess_risk, materiality
from atech_review.cycle_screening.route import apply_rarity, build_units, route
from atech_review.cycle_screening.text_signals import TextHit, TextSignalDraft, build_texts, verify_hits
from atech_review.facts import LedgerIndex, build_context
from atech_review.schema import PERSPECTIVE_CODES, Case, Claim, RowDecision, TriageDraft
from atech_review.stage12_graph import build_stage12_graph


@pytest.fixture(scope="module")
def cfg():
    return load_config()


@pytest.fixture(scope="module")
def result_no_llm(data, settings, cfg):
    return run_cycle_screening(data, settings["closing_date"], cfg, llm=None)


def _cutoff_window(index, cfg):
    days = cfg["reasons"]["RC-1"]["window_days"]
    return index.closing - timedelta(days=days - 1), index.closing


def _selected(result, code=None):
    """증빙 확인 대상 전표 = Case 전표 ∪ 절차 목록 전표 (code가 있으면 그 사유로 걸린 것만)."""
    in_cases = {t for c in result.cases if code is None or code in {r.code for r in c.reasons} for t in c.txn_ids}
    in_lists = {i.txn_id for p in result.procedure_lists for i in p.items if code is None or code in i.reason_codes}
    return in_cases | in_lists


def _codes(case_or_unit):
    return {r.code for r in getattr(case_or_unit, "reasons", [])} or {s.code for s in case_or_unit.signals}


# ── 중요성 ────────────────────────────────────────────────────────────
def test_materiality_uses_income_and_standard_ratios(data, cfg):
    m = materiality(data, cfg["materiality"])
    assert m.basis == "operating_income"
    assert m.overall == int(m.basis_amount * cfg["materiality"]["operating_income_ratio"])
    assert m.performance == int(m.overall * cfg["materiality"]["performance_ratio"])
    assert m.trivial == int(m.overall * cfg["materiality"]["trivial_ratio"])


def test_materiality_falls_back_to_revenue_when_loss_making(data, cfg):
    loss = data.model_copy(deep=True)
    name = cfg["materiality"]["basis_items"]["operating_income"][0]
    loss.financials.items[name] = {y: -abs(v) for y, v in loss.financials.items[name].items()}
    assert materiality(loss, cfg["materiality"]).basis == "revenue"


# ── 매출·수금 절차 ────────────────────────────────────────────────────
def test_every_material_closing_window_sale_is_selected(data, index, cfg, result_no_llm):
    """기간귀속 위험은 원장으로 해소되지 않으므로 기준 금액 이상의 결산 직전 매출은 모두 Cut-off 대상이 된다
    (이상 사유가 있으면 Case, 범위 사유만 있으면 Cut-off 절차 목록)."""
    result, _, _ = result_no_llm
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    start, end = _cutoff_window(index, cfg)
    window = [t for t in data.sales if start <= t.date <= end and t.amount >= risk.materiality.performance]
    assert window
    assert {t.txn_id for t in window} <= _selected(result, "RC-1")


def test_closing_window_below_key_item_is_not_a_case_by_itself(data, index, cfg):
    """RC-1은 개별 중요 항목만 잡는다. 그 아래 결산 직전 매출은 진단으로만 남는다."""
    from atech_review.cycle_screening.procedures import revenue_signals

    risk = assess_risk(data, index.closing, cfg)
    signals, diagnostics = revenue_signals(data, index, risk, cfg)
    rc1 = {t for s in signals if s.code == "RC-1" for t in s.txn_ids}
    assert all(index.by_id[t].amount >= risk.materiality.performance for t in rc1)
    small = data.model_copy(deep=True)
    start, end = _cutoff_window(index, cfg)
    for t in small.sales:
        if start <= t.date <= end:
            t.amount = risk.materiality.performance - 1
    small_index = LedgerIndex(small, build_context(small, index.closing))
    signals, diagnostics = revenue_signals(small, small_index, risk, cfg)
    assert not [s for s in signals if s.code == "RC-1"]
    assert any(d.get("code") == "RC-1" and d.get("below_key_item") for d in diagnostics)


def test_major_customer_uses_revenue_share_not_rank(data, index, cfg):
    from atech_review.cycle_screening.procedures import revenue_signals

    risk = assess_risk(data, index.closing, cfg)
    signals, _ = revenue_signals(data, index, risk, cfg)
    rt1 = {s.counterparty_code for s in signals if s.code == "RT-1"}
    share = cfg["reasons"]["RT-1"]["min_share"]
    assert rt1 == {c for c, p in index.profiles["AR"].items() if p.share_of_ledger >= share}


def test_scope_reasons_are_bounded_by_materiality_not_volume(data, settings, cfg):
    """범위 절차(RC-1, RT-1)의 Case 수는 거래 건수가 아니라 중요성·비중으로 상한이 정해진다.

    RC-1 전표 수 ≤ 결산 직전 매출 합계 / 수행중요성, RT-1 거래처 수 ≤ 1 / 기준 비중.
    거래처를 k배 늘리고 재무 수치도 k배로 키워도 이 상한은 변하지 않는다.
    """
    k = 5
    sales, expenses = [], []
    for i in range(k):
        def copy(t, i=i):
            return t.model_copy(update={"counterparty_code": f"{t.counterparty_code}~{i}",
                                        "counterparty_name": f"{t.counterparty_name}~{i}",
                                        "txn_id": f"{t.txn_id}~{i}"})
        sales += [copy(t) for t in data.sales]
        expenses += [copy(t) for t in data.expenses]
    fin = data.financials.model_copy(update={
        "items": {a: {y: v * k for y, v in ys.items()} for a, ys in data.financials.items.items()},
        "monthly_sales": {m: {y: v * k for y, v in ys.items()} for m, ys in data.financials.monthly_sales.items()}})
    big = data.model_copy(update={"sales": sales, "expenses": expenses, "financials": fin})
    result, _, _ = run_cycle_screening(big, settings["closing_date"], cfg, llm=None)
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    days = cfg["reasons"]["RC-1"]["window_days"]
    start = settings["closing_date"] - timedelta(days=days - 1)
    window_total = sum(t.amount for t in big.sales if start <= t.date <= settings["closing_date"])
    rc1 = {t for c in result.cases for r in c.reasons if r.code == "RC-1" for t in r.txn_ids}
    rt1 = {c.counterparty_code for c in result.cases for r in c.reasons if r.code == "RT-1"}
    assert len(rc1) <= window_total / risk.materiality.performance
    assert len(rt1) <= 1 / cfg["reasons"]["RT-1"]["min_share"]


def test_non_expense_postings_leave_expense_procedures(data, index, cfg):
    """비용원장의 자산·부채 전기는 비용 절차에서 빠지고, 개별 중요 항목이면 PC-4로 잡힌다."""
    from atech_review.cycle_screening.procedures import expense_signals

    risk = assess_risk(data, index.closing, cfg)
    mixed = data.model_copy(deep=True)
    big = max(mixed.expenses, key=lambda t: t.amount)
    big.posting_class = "자산"
    big.amount = max(big.amount, risk.materiality.performance)
    for t in mixed.expenses:
        if t is not big:
            t.posting_class = "비용"
    mixed_index = LedgerIndex(mixed, build_context(mixed, index.closing))
    signals, diagnostics = expense_signals(mixed, mixed_index, risk, cfg)
    pc4 = [s for s in signals if s.code == "PC-4"]
    assert [s.txn_ids for s in pc4] == [[big.txn_id]]
    expense_only = {"PO-1", "PO-2", "PO-3", "PC-1", "PP-1", "PX-1"}
    assert not any(big.txn_id in s.txn_ids for s in signals if s.code in expense_only)
    assert any(d.get("code") == "PC-4" and d.get("non_pl_rows") == 1 for d in diagnostics)


def test_missing_posting_class_means_expense(data, index, cfg):
    from atech_review.cycle_screening.procedures import is_expense

    assert all(is_expense(t, cfg) for t in data.expenses)  # 원본은 분류 열이 없다


def _monthly_vendor(data, months, amount=10_000_000):
    """임의 거래처의 월 1회 정기 비용을 months(1~12)에 만든다."""
    base = data.expenses[0]
    year = base.date.year
    return [base.model_copy(update={"txn_id": f"SYN-{m:02d}", "counterparty_code": "SYN",
                                    "counterparty_name": "정기거래처",
                                    "date": base.date.replace(year=year, month=m, day=10), "amount": amount,
                                    "account_name": "지급수수료", "memo": f"{m}월 정기 지급", "posting_class": None})
            for m in months]


def test_regular_cost_stopping_before_closing_is_completeness_risk(data, index, cfg):
    from atech_review.cycle_screening.procedures import expense_signals

    risk = assess_risk(data, index.closing, cfg)
    for months, expect in ((range(1, 12), True), (range(1, 13), False)):
        d = data.model_copy(deep=True)
        d.expenses = d.expenses + _monthly_vendor(data, months)
        signals, _ = expense_signals(d, LedgerIndex(d, build_context(d, index.closing)), risk, cfg)
        hit = [s for s in signals if s.code == "PO-5" and s.counterparty_code == "SYN"]
        assert bool(hit) is expect
        if hit:
            assert hit[0].assertion == "completeness" and "1개월분" in hit[0].fact


def test_expense_quantity_times_price_mismatch(data, index, cfg):
    from atech_review.cycle_screening.procedures import expense_signals

    risk = assess_risk(data, index.closing, cfg)
    d = data.model_copy(deep=True)
    t = d.expenses[0]
    t.quantity, t.unit_price = 3, t.amount // 3 + 1000
    signals, _ = expense_signals(d, LedgerIndex(d, build_context(d, index.closing)), risk, cfg)
    assert [s.txn_ids for s in signals if s.code == "PA-1"] == [[t.txn_id]]


def test_every_key_item_is_selected(data, result_no_llm):
    """안전망: 수행중요성 이상 전표는 어떤 유형이든 Case 또는 절차 목록에 들어간다."""
    result, _, _ = result_no_llm
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    key = {t.txn_id for t in data.sales + data.expenses if t.amount >= risk.materiality.performance}
    assert key <= _selected(result)


def test_key_item_net_covers_llm_excluded_key_items(data, index, cfg):
    from atech_review.cycle_screening.models import UnitDecision
    from atech_review.cycle_screening.route import key_item_net

    risk = assess_risk(data, index.closing, cfg)
    big = [t for t in data.sales + data.expenses if t.amount >= risk.materiality.performance]
    assert big
    signals = [_signal("RA-3", "llm", big[0])]
    units = build_units(signals, index)
    excluded = {uid: UnitDecision(unit_id=uid, outcome="exclude", decided_by="AI", reason="정상") for uid in units}
    units2, decisions2 = key_item_net(units, excluded, index, risk, cfg)
    covered = {t for uid, d in decisions2.items() if d.outcome == "include" for t in units2[uid].txn_ids}
    assert {t.txn_id for t in big} <= covered
    assert all(s.code == "XK-1" for uid in set(units2) - set(units) for s in units2[uid].signals)


def test_coverage_table_lists_every_reason_and_assertion(cfg, result_no_llm):
    cov = cfg["coverage"]
    for code, r in cfg["reasons"].items():
        if r["cycle"] in cov:  # XK-1(any)은 모든 주장에 걸친 안전망
            assert code in cov[r["cycle"]][r["assertion"]]["procedures"], code
    for cycle, assertions in cfg["assertions"].items():
        assert set(assertions) - {"key_item", "sample"} <= set(cov[cycle]), cycle
    for cycle, assertions in cov.items():
        for name, spec in assertions.items():
            assert spec["procedures"] or spec.get("note"), (cycle, name)  # 빈 주장은 이유를 적는다
    result, _, _ = result_no_llm
    rows = result.diagnostics["coverage"]
    assert {r["status"] for r in rows} <= {"covered", "partial", "not_run", "out_of_ledger"}
    assert len(rows) == sum(len(a) for a in cov.values())


def test_cutoff_crossing_requires_shipment_after_closing(data, index, cfg):
    from atech_review.cycle_screening.procedures import revenue_signals

    risk = assess_risk(data, index.closing, cfg)
    signals, _ = revenue_signals(data, index, risk, cfg)
    rc2 = {t for s in signals if s.code == "RC-2" for t in s.txn_ids}
    for t in data.sales:
        crossing = t.ship_date is not None and t.date <= index.closing < t.ship_date
        assert (t.txn_id in rc2) == crossing, t.txn_id


def test_fixed_price_signal_survives_small_price_noise(data, settings, cfg):
    """v1_price 변형과 같은 조건: 고정 단가 거래처의 단가를 ±1% 흔들어도 계약조건 Case가 남는다."""
    from atech_review.cycle_screening.procedures import revenue_signals
    from atech_review.facts import LedgerIndex, build_context

    index = LedgerIndex(data, build_context(data, settings["closing_date"]))
    risk = assess_risk(data, index.closing, cfg)
    fixed = {s.counterparty_code for s in revenue_signals(data, index, risk, cfg)[0] if s.code == "RT-3"}
    if not fixed:
        pytest.skip("고정 단가 거래처가 없는 데이터")
    code = sorted(fixed)[0]
    noisy = data.model_copy(deep=True)
    k = 0
    for t in noisy.sales:
        if t.counterparty_code == code and t.unit_price and t.quantity:
            k += 1
            t.unit_price = int(t.unit_price * (1 + (k % 3 - 1) * 0.01))
            t.amount = t.quantity * t.unit_price
    result, _, _ = run_cycle_screening(noisy, settings["closing_date"], cfg, llm=None)
    terms = [c for c in result.cases if c.counterparty_code == code and "terms" in c.assertions]
    listed = [i for p in result.procedure_lists if p.assertion == "terms" for i in p.items
              if i.counterparty_code == code]
    codes = {r.code for c in terms for r in c.reasons} | {r for i in listed for r in i.reason_codes}
    assert (terms or listed) and {"RT-2", "RT-3"} & codes


def test_cutoff_case_survives_added_history(data, settings, cfg, result_no_llm):
    """v2_history 변형과 같은 조건: 결산 직전 1건뿐인 거래처에 연중 이력을 추가해도 기간귀속 Case가 남는다."""
    result, _, _ = result_no_llm
    single = [c for c in result.cases if "RO-2" in {r.code for r in c.reasons} and "RC-1" in {r.code for r in c.reasons}
              and c.ledger == "AR" and len(c.txn_ids) == 1]
    if not single:
        pytest.skip("결산 직전 1건뿐인 거래처가 없는 데이터")
    code = single[0].counterparty_code
    varied = data.model_copy(deep=True)
    src = next(t for t in varied.sales if t.counterparty_code == code)
    for i, month in enumerate((6, 9)):
        day = src.date.replace(month=month, day=15)
        varied.sales.append(src.model_copy(update={"txn_id": f"{src.txn_id}-H{i}", "date": day, "ship_date": day}))
    after, _, _ = run_cycle_screening(varied, settings["closing_date"], cfg, llm=None)
    # 이력이 생기면 발생(RO) 이상 사유는 사라질 수 있지만 RC-1 Cut-off 대상에서는 빠지지 않는다
    assert src.txn_id in _selected(after, "RC-1"), "이력이 생겨도 기간귀속 위험은 원장으로 해소되지 않는다"


# ── 희소성 · route ────────────────────────────────────────────────────
def _signal(code, effect, txn, assertion="accuracy", cycle="revenue_collection"):
    return Signal(code=code, cycle=cycle, assertion=assertion, effect=effect, ledger=txn.ledger,
                  counterparty_code=txn.counterparty_code, txn_ids=[txn.txn_id], fact="test")


def test_rarity_downgrades_common_anomalies_but_not_unresolvable_risks(data, index):
    common = [_signal("RA-1", "llm", t) for t in data.sales]
    include = [_signal("RC-1", "include", t, assertion="cutoff") for t in data.sales]
    kept, diagnostics = apply_rarity(common + include, index, max_share=0.10)
    assert {s.code for s in kept} == {"RC-1"}
    assert diagnostics[0]["code"] == "RA-1"


def test_route_excludes_only_trivial_amounts(data, index, cfg):
    t_small = min(data.sales + data.expenses, key=lambda t: t.amount)
    t_big = max(data.sales, key=lambda t: t.amount)
    mat = Materiality(basis="revenue", basis_item="x", basis_amount=0, overall=0,
                      performance=t_big.amount + 1, trivial=t_small.amount)
    risk = RiskAssessment(materiality=mat)
    signals = [_signal("RC-1", "include", t_small, "cutoff") if t_small.ledger == "AR"
               else _signal("PO-1", "include", t_small, "occurrence", "acquisition_payment"),
               _signal("RC-1", "include", t_big, "cutoff"), _signal("RA-3", "llm", t_big)]
    units = build_units(signals, index)
    decisions = route(units, risk, set(), cfg)
    by_code = {units[u].txn_ids[0] + units[u].assertion: d for u, d in decisions.items()}
    assert by_code[t_small.txn_id + units[next(iter(units))].assertion].outcome == "exclude"
    big_cutoff = by_code[t_big.txn_id + "cutoff"]
    assert big_cutoff.outcome == "include" and big_cutoff.priority == "Low"  # 기준 미만이어도 제외하지 않음
    assert by_code[t_big.txn_id + "accuracy"].outcome == "llm"


def test_unresolvable_units_never_reach_llm(result_no_llm):
    _, trace, _ = result_no_llm
    for uid, unit in trace["units"].items():
        effects = {s["effect"] for s in unit["signals"]}
        if "include" in effects:
            assert trace["decisions"][uid]["decided_by"] == "Code", uid


def test_without_llm_nothing_is_excluded_by_ai(result_no_llm):
    result, trace, usage = result_no_llm
    assert result.stats["pruned_by_ai"] == 0
    assert usage["total_tokens"] == 0
    llm_units = [u for u, d in trace["decisions"].items() if d["decided_by"] == "AI"]
    assert all(trace["decisions"][u]["outcome"] == "include" and trace["decisions"][u]["judgment_failed"]
               for u in llm_units)


# ── 가짜 LLM: 제외는 검산을 통과한 근거가 있을 때만 ──────────────────
class FakeLLM:
    """판정 행마다 normal=true를 낸다. honest=True면 원장에서 계산한 근거를, 아니면 틀린 근거를 낸다."""

    def __init__(self, index, honest: bool):
        self.index, self.honest, self.calls = index, honest, []

    def parse(self, node, system, user, schema, effort, max_output_tokens):
        self.calls.append((node, effort))
        call = LLMCall(node=node, model="fake", effort=effort, input_tokens=10, output_tokens=5)
        if schema is TextSignalDraft:
            return TextSignalDraft(), call
        decisions = []
        for uid, txn_id in re.findall(r"\[(U\d{3})\][^\n]*\n(?:.*\n)*?\s+- ((?:AR|AP)-[\w-]+)", user):
            t = self.index.by_id[txn_id]
            others = [o.amount for o in self.index.by_party[t.ledger][t.counterparty_code] if o.txn_id != txn_id]
            ratio = round(t.amount / statistics.mean(others), 3) if others else 1.0
            value = str(ratio if self.honest else ratio * 3 + 1)
            decisions.append(RowDecision(row_id=uid, fact="평소 거래로 설명됨", normal=True, claims=[
                Claim(type="amount_ratio_to_others", txn_id=txn_id, value=value)]))
        return TriageDraft(decisions=decisions), call


def test_fake_llm_with_verified_claims_can_exclude(data, settings, cfg, index):
    llm = FakeLLM(index, honest=True)
    result, trace, usage = run_cycle_screening(data, settings["closing_date"], cfg, llm=llm)
    ai_units = [u for u, d in trace["decisions"].items() if d["decided_by"] == "AI"]
    if not ai_units:
        pytest.skip("LLM 판정 단위가 없는 데이터")
    excluded = [u for u in ai_units if trace["decisions"][u]["outcome"] == "exclude"]
    assert excluded and result.stats["pruned_by_ai"] == len(excluded)
    for u in excluded:  # 남긴 근거는 원장에서 다시 계산해도 맞다
        unit = trace["units"][u]
        for c in trace["decisions"][u]["claims"]:
            assert verify_claim(Claim(**c), index, unit["ledger"], unit["counterparty_code"]) is None
    assert usage["successful_requests"] == len(llm.calls)


def test_fake_llm_with_wrong_claims_is_retried_then_kept(data, settings, cfg, index):
    llm = FakeLLM(index, honest=False)
    result, trace, _ = run_cycle_screening(data, settings["closing_date"], cfg, llm=llm)
    ai_units = [u for u, d in trace["decisions"].items() if d["decided_by"] == "AI"]
    if not ai_units:
        pytest.skip("LLM 판정 단위가 없는 데이터")
    assert result.stats["pruned_by_ai"] == 0
    assert all(trace["decisions"][u]["judgment_failed"] for u in ai_units)
    efforts = [e for node, e in llm.calls if node.startswith("judge")]
    assert cfg["llm"]["retry_effort"] in efforts  # 재질문은 더 높은 effort로


# ── 문구 신호 ─────────────────────────────────────────────────────────
def test_text_signal_quotes_must_exist_in_source(data):
    texts, _ = build_texts(data)
    memo_id = next(tid for tid in texts if tid.startswith("M"))
    real = texts[memo_id].split(":", 1)[1].strip()
    draft = TextSignalDraft(hits=[TextHit(text_id=memo_id, code="RX-4", quote=real),
                                  TextHit(text_id=memo_id, code="RX-4", quote="원장에 없는 문구"),
                                  TextHit(text_id=memo_id, code="PC-3", quote=real)])
    hits, _, errors = verify_hits(draft, texts)
    assert len(hits) == 1 and len(errors) == 2


def test_text_batches_split_by_kind_and_size(data):
    from atech_review.cycle_screening.text_signals import text_batches

    texts, _ = build_texts(data)
    batches = text_batches(texts, 5)
    flat = [tid for b in batches for tid in b]
    assert sorted(flat) == sorted(texts) and len(flat) == len(set(flat))
    assert all(len(b) <= 5 for b in batches)
    assert all(len({tid[0] for tid in b}) == 1 for b in batches)  # 매출 적요와 비용 쌍을 섞지 않는다


def test_text_signals_calls_once_per_batch(data, cfg):
    from atech_review.cycle_screening.text_signals import text_batches, text_signals

    class Recorder:
        def __init__(self):
            self.calls = []

        def parse(self, node, system, user, schema, effort, max_output_tokens):
            self.calls.append(node)
            return TextSignalDraft(), LLMCall(node=node, model="fake", effort=effort)

    small = {**cfg, "llm": {**cfg["llm"], "text_batch_size": 5}}
    llm = Recorder()
    _, diagnostics, calls = text_signals(data, small, llm, budget_left=10**6)
    texts, _ = build_texts(data)
    assert len(llm.calls) == len(calls) == len(text_batches(texts, 5))


# ── 출력 형식 호환 ─────────────────────────────────────────────────────
def test_cases_keep_stage3_contract(result_no_llm, cfg):
    result, _, _ = result_no_llm
    assert result.cases
    for c in result.cases:
        Case.model_validate(c.model_dump())
        codes = "|".join(PERSPECTIVE_CODES.values())
        assert re.fullmatch(rf"SCR-({codes})-{re.escape(c.counterparty_code)}", c.case_id)
        assert c.reasons and c.cycle and c.assertions and c.docs_to_check and c.hypothesis
        assert c.total_amount == sum(t.amount for t in c.transactions)
    assert len({c.case_id for c in result.cases}) == len(result.cases)
    parties = [(c.ledger, c.counterparty_code, c.cycle) for c in result.cases]
    assert len(set(parties)) == len(parties)  # 같은 원장·거래처·순환은 Case 하나


def test_merged_case_prefers_cutoff_perspective(result_no_llm):
    """증빙 단계의 기간귀속 검사는 관점 이름(연말·해외)으로 켜지므로, 기간귀속 주장이 있으면 그 관점이 대표다."""
    result, _, _ = result_no_llm
    for c in result.cases:
        if c.cycle == "revenue_collection" and "cutoff" in c.assertions:
            assert c.perspective in ("연말 고액매출", "신규 해외거래")


def test_every_case_gets_a_review_depth(result_no_llm, cfg):
    """범위 사유만 걸린 Case는 확인 목록, 이상 사유가 있고 금액이 크거나 주장이 겹치면 정밀 검토."""
    result, _, _ = result_no_llm
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    scope = set(cfg["review_depth"]["scope_reasons"])
    assert {c.review_depth for c in result.cases} <= {"full", "check"}
    for c in result.cases:
        anomaly = {r.code for r in c.reasons} - scope
        assert c.depth_reason
        if c.judgment_failed:
            assert c.review_depth == "full"
        elif not anomaly:
            assert c.review_depth == "check"
        elif (sum(t.amount for t in c.transactions
                  if t.txn_id in {x for r in c.reasons if r.code not in scope for x in r.txn_ids})
              >= risk.materiality.performance
              or len({r.assertion for r in c.reasons if r.code not in scope})
              >= cfg["review_depth"]["full_min_assertions"]):
            assert c.review_depth == "full"
        else:
            assert c.review_depth == "check"
    depths = [c.review_depth for c in result.cases]
    assert depths == sorted(depths, key=lambda d: d != "full")  # 정밀 검토가 앞
    st = result.stats
    assert st["cases_full_review"] + st["cases_check_list"] == st["cases"]


def test_stage12_graph_stops_on_normalization_error(tmp_path, settings):
    graph = build_stage12_graph(llm=None)
    state = graph.invoke({"data_dir": tmp_path, "files": settings["files"], "closing_date": settings["closing_date"]})
    assert state.get("error") and "screening" not in state


def test_stage12_graph_runs_normalize_then_screening(settings):
    from atech_review.config import PROJECT_ROOT

    path = PROJECT_ROOT / settings["data_dir"]
    if any(not (path / n).is_file() for n in settings["files"].values()):
        pytest.skip("입력 자료 없음")
    state = build_stage12_graph(llm=None).invoke(
        {"data_dir": path, "files": settings["files"], "closing_date": settings["closing_date"]})
    assert not state.get("error")
    assert state["screening"].cases and "data_quality" in state["screening"].diagnostics


def test_revenue_fraud_risk_is_presumed_unless_rebutted(data, index, cfg):
    """감사기준서 240 문단 26: 수익인식 부정위험은 지표와 무관하게 가정하고, 반박 근거가 있어야만 거둔다."""
    import copy

    risk = assess_risk(data, index.closing, cfg)
    assert {"revenue_collection.occurrence", "revenue_collection.cutoff"} <= set(risk.elevated)
    rebutted = copy.deepcopy(cfg)
    for item in rebutted["risk"]["presumed"]:
        item["rebuttal"] = "단일 제품·현금 판매로 판단 여지가 없음 (예시)"
    notes = assess_risk(data, index.closing, rebutted).notes
    assert any("가정 반박" in n for n in notes)


def test_handoff_lists_findings_procedures_and_gaps(result_no_llm, cfg):
    result, _, _ = result_no_llm
    handoff = result.diagnostics["handoff"]
    assert [p["id"] for p in handoff["required_procedures"]] == [p["id"] for p in cfg["handoff"]["required_procedures"]]
    assert all(p["standard"] and p["detail"] for p in handoff["required_procedures"])
    statuses = {g["status"] for g in handoff["coverage_gaps"]}
    assert "out_of_ledger" in statuses and "covered" not in statuses
    common = [d for d in result.diagnostics["signals"] if d.get("type") == "common_signal"]
    assert len([f for f in handoff["ledger_findings"] if f["kind"] == "common_signal"]) == len(common)


# ── 모집단 완전성과 표본 ──────────────────────────────────────────────
def _complete_expenses(data, cfg):
    """재무요약의 비용 계정 금액을 원장 합계로 맞춰 비용원장을 완전한 모집단으로 만든다."""
    from atech_review.cycle_screening.procedures import is_expense

    d = data.model_copy(deep=True)
    cur = max(y for v in d.financials.items.values() for y in v)
    for name in list(d.financials.items):
        total = sum(t.amount for t in d.expenses if t.account_name == name and is_expense(t, cfg))
        if total:
            d.financials.items[name][cur] = float(total)
    return d


def test_extract_ledger_is_flagged_incomplete_and_not_sampled(result_no_llm):
    """원장 합계가 재무요약보다 작은 원장(발췌본)은 표본을 뽑지 않고 완전한 모집단 확보를 인계한다."""
    result, _, _ = result_no_llm
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    completeness = risk.indicators["ledger_completeness"]
    for ledger, c in completeness.items():
        short = [r for r in c["checks"] if r["share"] < 1 - c["tolerance"]]
        assert (c["status"] == "incomplete") == bool(short), ledger
    signals = result.diagnostics["signals"]
    skipped = {x["ledger"] for x in signals if x.get("type") == "residual_sample_skipped"}
    sampled = {x["ledger"] for x in signals if x.get("type") == "residual_sample"}
    incomplete = {ledger for ledger, c in completeness.items() if c["status"] == "incomplete"}
    assert skipped <= incomplete and not (sampled & incomplete)
    for case in result.cases:  # 발췌본 원장에서는 표본 사유가 붙지 않는다
        if case.ledger in incomplete:
            assert "XS-1" not in {r.code for r in case.reasons}
    handoff = result.diagnostics["handoff"]
    assert {x["ledger"] for x in handoff["population_limits"]} == skipped
    if skipped:
        assert "HP-8" in {p["id"] for p in handoff["required_procedures"]}


def test_complete_expense_ledger_is_sampled(data, settings, cfg):
    """같은 비용원장이라도 재무요약과 대사되면 완전한 모집단으로 보고 표본을 뽑는다."""
    d = _complete_expenses(data, cfg)
    result, _, _ = run_cycle_screening(d, settings["closing_date"], cfg, llm=None)
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    assert risk.indicators["ledger_completeness"]["AP"]["status"] == "complete"
    signals = result.diagnostics["signals"]
    assert not [x for x in signals if x.get("type") == "residual_sample_skipped" and x["ledger"] == "AP"]
    assert [x for x in signals if x.get("type") == "residual_sample" and x["ledger"] == "AP"]


def test_incomplete_population_can_still_be_sampled_when_configured(data, settings, cfg):
    sample_cfg = {**cfg, "sampling": {**cfg["sampling"], "incomplete_population": "sample"}}
    result, _, _ = run_cycle_screening(data, settings["closing_date"], sample_cfg, llm=None)
    signals = result.diagnostics["signals"]
    assert not [x for x in signals if x.get("type") == "residual_sample_skipped"]


# ── 위험 기반 수행중요성 ──────────────────────────────────────────────
def test_performance_ratio_follows_indicator_risk(data, settings, cfg):
    """재무 지표로 위험이 높아지면 낮은 수행중요성 비율, 아니면 기본 비율. 수익인식 가정만으로는 낮추지 않는다."""
    mc = cfg["materiality"]
    risk = assess_risk(data, settings["closing_date"], cfg)
    indicator_risk = [n for n in risk.notes if n.startswith(("XC-1 매출채권 증가율", "XC-3 결산월"))]
    expected = mc["performance_ratio_high_risk"] if indicator_risk else mc["performance_ratio"]
    assert risk.materiality.performance_ratio == expected
    assert risk.materiality.performance == int(risk.materiality.overall * expected)
    assert risk.materiality.trivial == int(risk.materiality.overall * mc["trivial_ratio"])  # 전체 중요성 기준 유지

    # 채권·결산월 지표를 전기와 같게 만들면 수익인식 가정이 남아 있어도 기본 비율로 돌아간다
    calm = data.model_copy(deep=True)
    items = calm.financials.items
    rev = items["매출액"]
    prev, cur = sorted(rev)[-2:]
    ar_name = next(n for n in cfg["risk"]["receivable_items"] if n in items)
    items[ar_name][cur] = items[ar_name][prev] * rev[cur] / rev[prev]
    for values in calm.financials.monthly_sales.values():
        values[cur] = values[prev] * rev[cur] / rev[prev]
    calm_risk = assess_risk(calm, settings["closing_date"], cfg)
    assert {"revenue_collection.occurrence", "revenue_collection.cutoff"} <= set(calm_risk.elevated)  # 가정은 그대로
    assert calm_risk.materiality.performance_ratio == mc["performance_ratio"]
