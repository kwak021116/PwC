"""finalize 노드 (Code) — 판정 결과를 기존 ScreeningResult/Case 형식으로 조립한다.

Stage 3~6과 프론트가 그대로 동작하도록 perspective·case_id(SCR-<관점코드>-<거래처코드>)를
순환 × 주장에서 매핑하고, 같은 전표 집합은 기존 규칙(merge_identical_transaction_cases)으로 합친다.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from ..facts import LedgerIndex
from ..schema import (
    PERSPECTIVE_CODES,
    Case,
    CaseTransaction,
    Finding,
    NormalizedData,
    NotSelected,
    ScreeningResult,
)
from ..screening import merge_identical_transaction_cases
from .models import LLMCall, RiskAssessment, Unit, UnitDecision
from .route import PRIORITY_RANK, best


def perspective_of(unit: Unit, index: LedgerIndex) -> str:
    if unit.cycle == "acquisition_payment":
        return "반복적인 유사비용"
    if unit.assertion in ("terms", "accuracy"):
        return "주요 고객 거래"
    if unit.assertion == "occurrence" and index.profiles["AR"][unit.counterparty_code].is_foreign:
        return "신규 해외거래"
    return "연말 고액매출"


def _case_txn(index: LedgerIndex, txn_id: str) -> CaseTransaction:
    t = index.by_id[txn_id]
    return CaseTransaction(txn_id=t.txn_id, date=t.date, amount=t.amount, counterparty_name=t.counterparty_name,
                           item_name=t.item_name, account_name=t.account_name, ship_date=t.ship_date,
                           memo=t.memo, source=t.source)


def _finding(signal, cfg: dict[str, Any], unit: Unit) -> Finding:
    docs = cfg["assertions"].get(unit.cycle, {}).get(unit.assertion, {}).get("docs", [])
    return Finding(technique=f"{signal.code} {cfg['reasons'][signal.code]['name']}", description=signal.fact,
                   metrics={"cycle": unit.cycle, "assertion": unit.assertion, "effect": signal.effect,
                            "source": signal.source}, docs=docs)


def usage_totals(calls: list[LLMCall]) -> dict[str, int]:
    return {
        "prompt_tokens": sum(c.input_tokens for c in calls),
        "completion_tokens": sum(c.output_tokens for c in calls),
        "total_tokens": sum(c.input_tokens + c.output_tokens for c in calls),
        "cached_prompt_tokens": sum(c.cached_tokens for c in calls),
        "cache_write_tokens": sum(c.cache_write_tokens for c in calls),
        "reasoning_tokens": sum(c.reasoning_tokens for c in calls),
        "successful_requests": sum(c.succeeded for c in calls),
        "failed_requests": sum(not c.succeeded for c in calls),
    }


def finalize(data: NormalizedData, index: LedgerIndex, risk: RiskAssessment, units: dict[str, Unit],
             decisions: dict[str, UnitDecision], diagnostics: list[dict[str, Any]], calls: list[LLMCall],
             cfg: dict[str, Any], closing: date) -> tuple[ScreeningResult, dict[str, Any]]:
    hyp = cfg["hypotheses"]
    included = {uid: d for uid, d in decisions.items() if d.outcome == "include"}
    # 같은 원장·거래처·관점의 포함 단위를 Case 하나로
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for uid in included:
        u = units[uid]
        groups[(u.ledger, u.counterparty_code, perspective_of(u, index))].append(uid)
    # 상향 신호(raise)는 같은 거래처 Case의 우선순위만 올린다
    raise_by_party: dict[tuple[str, str], list] = defaultdict(list)
    for u in units.values():
        for s in u.signals:
            if s.effect == "raise":
                raise_by_party[(u.ledger, u.counterparty_code)].append(s)

    cases: list[Case] = []
    for (ledger, code, perspective), uids in groups.items():
        members = [units[uid] for uid in uids]
        txn_ids = sorted({t for u in members for t in u.txn_ids}, key=lambda t: (index.by_id[t].date, t))
        txns = [_case_txn(index, t) for t in txn_ids]
        signals = [s for u in members for s in u.signals]
        extra = [s for s in raise_by_party[(ledger, code)] if s not in signals]
        member_decisions = [included[uid] for uid in uids]
        priority = best([d.priority for d in member_decisions]
                        + [s.priority for s in extra if s.priority != "Low"])
        assertions = list(dict.fromkeys(u.assertion for u in members))
        cycle = members[0].cycle
        reasons = [s.reason() for s in signals + extra]
        findings = [_finding(s, cfg, u) for u in members for s in u.signals]
        findings += [_finding(s, cfg, members[0]) for s in extra]
        failed = [d for d in member_decisions if d.judgment_failed]
        cases.append(Case(
            case_id=f"SCR-{PERSPECTIVE_CODES[perspective]}-{code}",
            perspective=perspective,
            findings=findings,
            ledger=ledger,
            counterparty_code=code,
            counterparty_name=members[0].counterparty_name,
            txn_ids=txn_ids,
            transactions=txns,
            total_amount=sum(t.amount for t in txns),
            period_from=txns[0].date,
            period_to=txns[-1].date,
            decided_by="Code" if any(d.decided_by == "Code" for d in member_decisions) else "AI",
            facts={s.code: s.fact for s in signals + extra},
            selection_reason=" / ".join(dict.fromkeys(d.reason for d in member_decisions)),
            docs_to_check=list(dict.fromkeys(
                doc for u in members
                for doc in cfg["assertions"].get(u.cycle, {}).get(u.assertion, {}).get("docs", []))),
            review_priority=priority,
            judgment_failed=bool(failed),
            failure_reasons=[e for d in failed for e in d.errors],
            cycle=cycle,
            assertions=assertions,
            reasons=reasons,
            hypothesis=" ".join(hyp.get(cycle, {}).get(a, "") for a in assertions).strip() or None,
        ))
    # 같은 전표 집합을 여러 관점이 잡으면 기존 규칙으로 합치고, 순환 Screening 필드도 합친다
    same_set: dict[tuple[str, str, tuple[str, ...]], list[Case]] = defaultdict(list)
    for c in cases:
        same_set[(c.ledger, c.counterparty_code, tuple(sorted(c.txn_ids)))].append(c)
    merged = []
    for c in merge_identical_transaction_cases(cases):
        group = same_set[(c.ledger, c.counterparty_code, tuple(sorted(c.txn_ids)))]
        if len(group) > 1:
            assertions = list(dict.fromkeys(a for g in group for a in g.assertions))
            c = c.model_copy(update={
                "assertions": assertions,
                "reasons": list({(r.code, tuple(r.txn_ids)): r for g in group for r in g.reasons}.values()),
                "hypothesis": " ".join(hyp.get(c.cycle or "", {}).get(a, "") for a in assertions).strip() or None,
            })
        merged.append(c)
    cases = merged
    cases.sort(key=lambda c: (PRIORITY_RANK[c.review_priority], -c.total_amount, c.case_id))

    not_selected = []
    for uid, d in decisions.items():
        if d.outcome != "exclude":
            continue
        u = units[uid]
        not_selected.append(NotSelected(
            perspective=perspective_of(u, index), ledger=u.ledger, counterparty_code=u.counterparty_code,
            counterparty_name=u.counterparty_name, txn_ids=u.txn_ids,
            findings=[_finding(s, cfg, u) for s in u.signals], facts={s.code: s.fact for s in u.signals},
            reason=d.reason, claims=d.claims, reasons=[s.reason() for s in u.signals], excluded_by=d.decided_by))
    not_selected.sort(key=lambda x: (x.perspective, x.counterparty_code))

    usage = usage_totals(calls)
    llm_units = [uid for uid, d in decisions.items() if d.decided_by == "AI"]
    stats = {
        "total_transactions": len(data.sales) + len(data.expenses),
        "total_counterparties": sum(len(p) for p in index.profiles.values()),
        "population_units": len(units),
        "population_counterparties": len({(u.ledger, u.counterparty_code) for u in units.values()}),
        "decided_by_code": sum(d.decided_by == "Code" for d in decisions.values()),
        "sent_to_ai": len(llm_units),
        "pruned_by_ai": sum(d.outcome == "exclude" and d.decided_by == "AI" for d in decisions.values()),
        "excluded_trivial": sum(d.outcome == "exclude" and d.decided_by == "Code" for d in decisions.values()),
        "cases": len(cases),
        "counterparties_with_cases": len({(c.ledger, c.counterparty_code) for c in cases}),
        "judgment_failed": sum(c.judgment_failed for c in cases),
        "linked_transactions": len({t for c in cases for t in c.txn_ids}),
        "llm_calls": len(calls),
        "llm_input_tokens": usage["prompt_tokens"],
        "llm_output_tokens": usage["completion_tokens"],
    }
    result = ScreeningResult(
        closing_date=closing,
        diagnostics={"engine": "cycle", "risk": risk.model_dump(mode="json"), "signals": diagnostics},
        cases=cases, not_selected=not_selected, stats=stats)
    trace = {
        "units": {uid: u.model_dump(mode="json") for uid, u in units.items()},
        "decisions": {uid: d.model_dump(mode="json") for uid, d in decisions.items()},
        "llm_calls": [c.model_dump(mode="json") for c in calls],
        "usage": usage,
    }
    return result, trace
