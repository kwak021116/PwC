"""route 노드 (Code) — 희소성 확인, 판정 단위 구성, 포함·제외·LLM 갈래 나누기.

넣는 건 쉽게, 빼는 건 어렵게: Code가 제외하는 경로는 "명백히 사소한 금액" 하나뿐이다.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..facts import LedgerIndex
from .models import JudgeBatch, RiskAssessment, Signal, Unit, UnitDecision

PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}


def best(priorities: list[str], default: str = "Low") -> str:
    return min(priorities, key=PRIORITY_RANK.__getitem__) if priorities else default


def apply_rarity(signals: list[Signal], index: LedgerIndex, max_share: float,
                 effects: tuple[str, ...] = ("llm", "raise")) -> tuple[list[Signal], list[dict[str, Any]]]:
    """이상치 기반 신호가 원장 전표의 max_share 넘게 걸리면 흔한 신호로 보고 진단으로 낮춘다."""
    hit: dict[tuple[str, str], set[str]] = defaultdict(set)
    for s in signals:
        if s.effect in effects:
            hit[(s.code, s.ledger)].update(s.txn_ids)
    common = {}
    for (code, ledger), txns in hit.items():
        total = len(index.ledgers[ledger]) or 1
        if len(txns) / total > max_share:
            common[(code, ledger)] = round(len(txns) / total, 4)
    kept = [s for s in signals if (s.code, s.ledger) not in common]
    diagnostics = [{"type": "common_signal", "code": code, "ledger": ledger, "share": share,
                    "note": f"원장 전표의 {share:.0%}에 걸려 이상 신호로 보지 않음 (기준 {max_share:.0%})"}
                   for (code, ledger), share in sorted(common.items())]
    return kept, diagnostics


def build_units(signals: list[Signal], index: LedgerIndex) -> dict[str, Unit]:
    groups: dict[tuple[str, str, str, str], list[Signal]] = defaultdict(list)
    for s in signals:
        if s.effect != "diagnostic":
            groups[(s.cycle, s.ledger, s.counterparty_code, s.assertion)].append(s)
    units: dict[str, Unit] = {}
    for n, ((cycle, ledger, code, assertion), items) in enumerate(sorted(groups.items()), 1):
        txn_ids = sorted({t for s in items for t in s.txn_ids}, key=lambda t: (index.by_id[t].date, t))
        unit_id = f"U{n:03d}"
        units[unit_id] = Unit(unit_id=unit_id, cycle=cycle, assertion=assertion, ledger=ledger,
                              counterparty_code=code, counterparty_name=index.profiles[ledger][code].counterparty_name,
                              txn_ids=txn_ids, amount=sum(index.by_id[t].amount for t in txn_ids), signals=items)
    return units


def include_threshold(unit: Unit, risk: RiskAssessment, elevated: set[str], cfg: dict[str, Any]) -> tuple[int, str]:
    key = f"{unit.cycle}.{unit.assertion}"
    level = cfg["assertions"].get(unit.cycle, {}).get(unit.assertion, {}).get("include_at", "performance")
    if key in elevated:
        level = cfg["risk"]["elevated_include_at"]
    return (risk.materiality.trivial if level == "trivial" else risk.materiality.performance), level


def route(units: dict[str, Unit], risk: RiskAssessment, elevated: set[str],
          cfg: dict[str, Any]) -> dict[str, UnitDecision]:
    trivial = risk.materiality.trivial
    decisions: dict[str, UnitDecision] = {}
    for uid, u in units.items():
        effects = {s.effect for s in u.signals}
        include = [s for s in u.signals if s.effect == "include"]
        if u.amount <= trivial:
            decisions[uid] = UnitDecision(unit_id=uid, outcome="exclude", decided_by="Code",
                                          reason=f"합계 {u.amount:,}원이 명백히 사소한 금액 {trivial:,}원 이하")
        elif include:
            threshold, level = include_threshold(u, risk, elevated, cfg)
            head = f"원장으로 해소할 수 없는 사유({', '.join(dict.fromkeys(s.code for s in include))})"
            if u.amount >= threshold:
                decisions[uid] = UnitDecision(
                    unit_id=uid, outcome="include", decided_by="Code", priority=best([s.priority for s in include]),
                    reason=f"{head} · 합계 {u.amount:,}원 ≥ 포함 기준 {threshold:,}원({level})")
            else:
                decisions[uid] = UnitDecision(
                    unit_id=uid, outcome="include", decided_by="Code", priority="Low",
                    reason=f"{head} · 합계 {u.amount:,}원 < 포함 기준 {threshold:,}원 → Low")
        elif "llm" in effects:
            decisions[uid] = UnitDecision(unit_id=uid, outcome="llm", decided_by="AI",
                                          priority=best([s.priority for s in u.signals if s.effect == "llm"]),
                                          reason="원장으로 해소될 수 있는 사유 → LLM 판정")
        elif "raise" in effects:
            decisions[uid] = UnitDecision(unit_id=uid, outcome="include", decided_by="Code", priority="Low",
                                          reason="희소한 상향 신호(" + ", ".join(dict.fromkeys(
                                              s.code for s in u.signals)) + ")만 있음 → Low")
        else:
            decisions[uid] = UnitDecision(unit_id=uid, outcome="diagnostic", decided_by="Code",
                                          reason="진단 신호만 있음")
    return decisions


def make_batches(units: dict[str, Unit], decisions: dict[str, UnitDecision], batch_size: int) -> list[JudgeBatch]:
    """LLM 판정 단위를 같은 순환·주장끼리 작은 배치로 묶는다 (질문을 좁혀 판정 품질을 지킨다)."""
    groups: dict[str, list[str]] = defaultdict(list)
    for uid, d in decisions.items():
        if d.outcome == "llm":
            groups[f"{units[uid].cycle}.{units[uid].assertion}"].append(uid)
    batches = []
    for group, uids in sorted(groups.items()):
        for start in range(0, len(uids), batch_size):
            batches.append(JudgeBatch(batch_id=f"{group}#{start // batch_size + 1}", group=group,
                                      unit_ids=uids[start:start + batch_size]))
    return batches
