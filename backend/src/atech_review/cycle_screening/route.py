"""route 노드 (Code) — 희소성 확인, 판정 단위 구성, 포함·제외·LLM 갈래 나누기.

넣는 건 쉽게, 빼는 건 어렵게: Code가 제외하는 경로는 "명백히 사소한 금액" 하나뿐이다.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from ..facts import LedgerIndex
from .models import JudgeBatch, RiskAssessment, Signal, Unit, UnitDecision

PRIORITY_RANK = {"High": 0, "Medium": 1, "Low": 2}


def best(priorities: list[str], default: str = "Low") -> str:
    return min(priorities, key=PRIORITY_RANK.__getitem__) if priorities else default


def apply_rarity(signals: list[Signal], index: LedgerIndex, max_share: float,
                 effects: tuple[str, ...] = ("llm", "raise"),
                 shift: dict[str, Any] | None = None) -> tuple[list[Signal], list[dict[str, Any]]]:
    """이상치 기반 신호가 원장 전표의 max_share 넘게 걸리면 흔한 신호로 보고 진단으로 낮춘다.

    예외(shift): 흔한 신호가 결산 분기에 몰려 있으면(분기 적중률 ≥ 나머지 기간의 multiple배) 흔한 잡음이 아니라
    체계적 변화(예: 4분기부터 잘못된 단가표)로 본다. 그 분기 전표를 XS-2로 포함한다 (원장으로 해소 불가).
    """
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
    parties: dict[tuple[str, str], set[str]] = defaultdict(set)
    for s in signals:
        if (s.code, s.ledger) in common:
            parties[(s.code, s.ledger)].add(s.counterparty_code)
    diagnostics = [{"type": "common_signal", "code": code, "ledger": ledger, "share": share,
                    "txns": len(hit[(code, ledger)]), "counterparties": len(parties[(code, ledger)]),
                    "example_txn_ids": sorted(hit[(code, ledger)])[:10],
                    "note": f"원장 전표의 {share:.0%}에 걸려 개별 이상으로 보지 않음 (기준 {max_share:.0%}) — "
                            "원장 단위 발견사항으로 넘김"}
                   for (code, ledger), share in sorted(common.items())]
    if shift:
        start = index.closing - timedelta(days=shift["window_days"] - 1)
        for (code, ledger) in sorted(common):
            ledger_txns = index.ledgers[ledger]
            in_q = {t.txn_id for t in ledger_txns if start <= t.date <= index.closing}
            rest = len(ledger_txns) - len(in_q)
            hits = hit[(code, ledger)]
            q_rate = len(hits & in_q) / (len(in_q) or 1)
            rest_rate = len(hits - in_q) / (rest or 1)
            if len(hits & in_q) < shift["min_hits"] or q_rate < shift["multiple"] * max(rest_rate, 1e-9):
                continue
            for s in signals:
                if (s.code, s.ledger) == (code, ledger):
                    q_txns = [t for t in s.txn_ids if t in in_q]
                    if q_txns:
                        kept.append(s.model_copy(update={
                            "code": "XS-2", "effect": "include", "priority": "Medium", "txn_ids": q_txns,
                            "fact": f"{code} 신호가 결산 분기에 몰림 (분기 {q_rate:.0%} vs 나머지 {rest_rate:.0%}) — "
                                    f"체계적 변화 가능성: {s.fact}"}))
            diagnostics.append({"type": "systematic_shift", "code": code, "ledger": ledger,
                                "closing_quarter_rate": round(q_rate, 4), "rest_rate": round(rest_rate, 4),
                                "note": "흔한 신호지만 결산 분기에 몰려 XS-2로 포함"})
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


CYCLE_OF_LEDGER = {"AR": "revenue_collection", "AP": "acquisition_payment"}


def examined_txns(units: dict[str, Unit], decisions: dict[str, UnitDecision], cfg: dict[str, Any],
                  also: tuple[str, ...] = ()) -> set[str]:
    """이상 사유로 포함된 단위의 전표 (= 실제로 그 위험을 확인받는 전표).

    범위 사유(RC-1·RT 등)만으로 포함된 전표는 확인할 가설이 따로 정해져 있어(예: 장려금 조항) 다른 위험은
    보지 않는다. 그래서 안전망·표본의 모집단에서 빼지 않는다. also에 든 코드(예: XK-1)는 확인된 것으로 본다.
    """
    scope = set(cfg["review_depth"]["scope_reasons"]) - set(also)
    return {t for uid, d in decisions.items() if d.outcome == "include"
            if any(s.code not in scope for s in units[uid].signals) for t in units[uid].txn_ids}


def key_item_net(units: dict[str, Unit], decisions: dict[str, UnitDecision], index: LedgerIndex,
                 risk: RiskAssessment, cfg: dict[str, Any]) -> tuple[dict[str, Unit], dict[str, UnitDecision]]:
    """안전망: 최종 판정 후 이상 사유로 확인받지 않는 개별 중요 항목을 XK-1로 포함한다.

    개별 중요 항목 = 전표 하나의 금액(절댓값)이 수행중요성 이상이거나, 같은 거래 상대(이름 정규화 기준, 코드가 달라도
    같은 회사로 봄)의 aggregate_window_days일 안 전표 절댓값 합계가 수행중요성 이상.
    - 기준 바로 아래로 나눈 거래, 취소·반품(음수)으로 합계를 줄인 거래, 코드를 나눈 같은 거래처도 잡는다.
    - LLM이 제외한 전표, 범위 사유로만 포함된 전표도 대상이다 (그 Case에 사유와 가설이 추가된다).
    """
    from .procedures import _norm_name

    r = cfg["reasons"]["XK-1"]
    level = r.get("key_item_at", "performance")
    threshold = risk.materiality.performance if level == "performance" else risk.materiality.trivial
    covered = examined_txns(units, decisions, cfg)
    window = r.get("aggregate_window_days", 0)
    by_entity: dict[tuple[str, str], list] = defaultdict(list)
    for ledger, txns in index.ledgers.items():
        for t in txns:
            if t.txn_id not in covered:
                by_entity[(ledger, _norm_name(t.counterparty_name) or t.counterparty_code)].append(t)
    groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(dict)
    for (ledger, _), txns in by_entity.items():
        txns.sort(key=lambda t: (t.date, t.txn_id))
        for i, first in enumerate(txns):
            w = [t for t in txns[i:] if (t.date - first.date).days <= window]
            if sum(abs(t.amount) for t in w) >= threshold:
                for t in w:
                    groups[(ledger, t.counterparty_code)][t.txn_id] = t
    new_units, new_decisions = dict(units), dict(decisions)
    for n, ((ledger, code), marked) in enumerate(sorted(groups.items()), len(units) + 1):
        txns = sorted(marked.values(), key=lambda t: (t.date, t.txn_id))
        cycle = CYCLE_OF_LEDGER[ledger]
        fact = (f"이상 사유로 확인받지 않는 개별 중요 항목 (전표 또는 같은 거래 상대 {window}일 합계의 절댓값 ≥ "
                f"수행중요성 {threshold:,}원): " + ", ".join(f"{t.txn_id} {t.date} {t.amount:,}원" for t in txns))
        signal = Signal(code="XK-1", cycle=cycle, assertion="key_item", effect="include",
                        priority=r.get("priority", "Medium"), ledger=ledger, counterparty_code=code,
                        txn_ids=[t.txn_id for t in txns], fact=fact)
        uid = f"U{n:03d}"
        new_units[uid] = Unit(unit_id=uid, cycle=cycle, assertion="key_item", ledger=ledger, counterparty_code=code,
                              counterparty_name=index.profiles[ledger][code].counterparty_name,
                              txn_ids=signal.txn_ids, amount=sum(t.amount for t in txns), signals=[signal])
        new_decisions[uid] = UnitDecision(unit_id=uid, outcome="include", decided_by="Code", priority=signal.priority,
                                          reason=f"안전망(XK-1) · 전표 {len(txns)}건이 수행중요성 {threshold:,}원 이상")
    return new_units, new_decisions
