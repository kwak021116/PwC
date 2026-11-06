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
def test_every_material_closing_window_sale_becomes_a_case(data, index, cfg, result_no_llm):
    """기간귀속 위험은 원장으로 해소되지 않으므로 기준 금액 이상의 결산 직전 매출은 모두 Case가 된다."""
    result, _, _ = result_no_llm
    risk = RiskAssessment.model_validate(result.diagnostics["risk"])
    start, end = _cutoff_window(index, cfg)
    window = [t for t in data.sales if start <= t.date <= end and t.amount >= risk.materiality.performance]
    assert window
    in_cases = {t for c in result.cases if any(r.code == "RC-1" for r in c.reasons) for t in c.txn_ids}
    assert {t.txn_id for t in window} <= in_cases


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
    assert terms and {"RT-2", "RT-3"} & {r.code for r in terms[0].reasons}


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
    kept = [c for c in after.cases if c.counterparty_code == code and "RC-1" in {r.code for r in c.reasons}]
    assert kept, "이력이 생겨도 기간귀속 위험은 원장으로 해소되지 않는다"
    assert src.txn_id in kept[0].txn_ids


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
