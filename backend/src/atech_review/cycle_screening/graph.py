"""거래순환 Screening LangGraph.

START → assess_risk → (병렬) revenue_procedures · expense_procedures · text_signals
      → route → (Send: 같은 주장끼리 배치) judge → collect ─ 재질문 → judge
                                                      └─ 안전망 XK-1 → 표본 XS-1 → finalize → END
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from ..facts import LedgerIndex, build_context
from .coverage import coverage_report
from .finalize import finalize
from .judge import judge, plan_retries
from .models import JudgeBatch, ScreeningState, UnitDecision
from .procedures import expense_signals, revenue_signals
from .risk import assess_risk
from .route import apply_rarity, build_units, key_item_net, make_batches, route
from .sampling import residual_sample
from .text_signals import LLM, text_signals


def _spent(state: dict[str, Any]) -> int:
    return sum(c.input_tokens + c.output_tokens for c in state.get("llm_calls", []))


def build_graph(cfg: dict[str, Any], llm: LLM | None):
    budget = cfg["llm"]["max_total_tokens"]
    batch_size = cfg["llm"]["batch_size"]

    def index_of(state) -> LedgerIndex:
        if "index" not in state:
            raise RuntimeError("index가 State에 없습니다.")
        return state["index"]

    def node_assess(state: ScreeningState):
        data = state["data"]
        index = LedgerIndex(data, build_context(data, state["closing_date"]))
        return {"risk": assess_risk(data, state["closing_date"], cfg), "index": index}

    def node_revenue(state):
        signals, diagnostics = revenue_signals(state["data"], index_of(state), state["risk"], cfg)
        return {"signals": signals, "diagnostics": diagnostics}

    def node_expense(state):
        signals, diagnostics = expense_signals(state["data"], index_of(state), state["risk"], cfg)
        return {"signals": signals, "diagnostics": diagnostics}

    def node_text(state):
        signals, diagnostics, calls = text_signals(state["data"], cfg, llm, budget - _spent(state))
        return {"signals": signals, "diagnostics": diagnostics, "llm_calls": calls}

    def node_route(state):
        index = index_of(state)
        signals, common = apply_rarity(state["signals"], index, cfg["rarity"]["max_share"],
                                       tuple(cfg["rarity"]["effects"]), cfg["rarity"].get("systematic_shift"))
        units = build_units(signals, index)
        elevated = set(state["risk"].elevated) | {d["key"] for d in state.get("diagnostics", [])
                                                  if d.get("type") == "elevate"}
        decisions = route(units, state["risk"], elevated, cfg)
        diagnostics = common + [{"type": "elevated_assertions", "keys": sorted(elevated)}]
        return {"units": units, "route_decisions": decisions, "batches": make_batches(units, decisions, batch_size),
                "diagnostics": diagnostics}

    def dispatch(state):
        sends = [Send("judge", {"batch": b, "units": state["units"], "index": state["index"],
                                "spent": _spent(state)}) for b in state.get("batches", [])]
        return sends or "finalize"

    def node_judge(payload):
        batch: JudgeBatch = payload["batch"]
        outcome, calls = judge(batch, payload["units"], payload["index"], cfg, llm, budget - payload["spent"])
        return {"judge_outcomes": [outcome], "llm_calls": calls}

    def node_collect(state):
        retry, _ = plan_retries(state.get("judge_outcomes", []), cfg["llm"]["max_retries"])
        batches = []
        for b in retry:  # 재질문도 배치 크기를 지킨다
            for start in range(0, len(b.unit_ids), batch_size):
                ids = b.unit_ids[start:start + batch_size]
                batches.append(b.model_copy(update={"batch_id": f"{b.batch_id}.{start // batch_size + 1}",
                                                    "unit_ids": ids,
                                                    "feedback": {u: b.feedback[u] for u in ids}}))
        return {"batches": batches}

    def node_finalize(state):
        index = index_of(state)
        decisions: dict[str, UnitDecision] = dict(state["route_decisions"])
        outcomes = state.get("judge_outcomes", [])
        for o in outcomes:
            decisions.update(o.accepted)
        _, failed = plan_retries(outcomes, cfg["llm"]["max_retries"])
        # 재질문 없이 끝난 실패(예산·LLM 없음 포함)도 포함으로 처리한다
        decisions.update(failed)
        for uid, d in decisions.items():
            if d.outcome == "llm":  # 판정 결과가 하나도 없는 단위 (방어적)
                decisions[uid] = UnitDecision(unit_id=uid, outcome="include", decided_by="AI", priority="Medium",
                                              reason="LLM 판정 결과가 없어 제외하지 않음", judgment_failed=True)
        units, decisions = key_item_net(state["units"], decisions, index, state["risk"], cfg)
        diagnostics = list(state.get("diagnostics", []))
        elevated = {k for d in diagnostics if d.get("type") == "elevated_assertions" for k in d["keys"]}
        units, decisions, sample_diag = residual_sample(units, decisions, index, state["risk"], cfg, elevated,
                                                        coverage_report(cfg, diagnostics))
        result, trace = finalize(state["data"], index, state["risk"], units, decisions,
                                 diagnostics + sample_diag, state.get("llm_calls", []), cfg, state["closing_date"])
        return {"result": result, "trace": trace}

    g = StateGraph(ScreeningState)
    g.add_node("assess_risk", node_assess)
    g.add_node("revenue_procedures", node_revenue)
    g.add_node("expense_procedures", node_expense)
    g.add_node("text_signals", node_text)
    g.add_node("route", node_route)
    g.add_node("judge", node_judge)
    g.add_node("collect", node_collect)
    g.add_node("finalize", node_finalize)
    g.add_edge(START, "assess_risk")
    for name in ("revenue_procedures", "expense_procedures", "text_signals"):
        g.add_edge("assess_risk", name)
    g.add_edge(["revenue_procedures", "expense_procedures", "text_signals"], "route")
    g.add_conditional_edges("route", dispatch, ["judge", "finalize"])
    g.add_edge("judge", "collect")
    g.add_conditional_edges("collect", dispatch, ["judge", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()
