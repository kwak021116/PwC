"""judge 노드 (LLM) + verify (Code) — 원장으로 해소될 수 있는 단위만 판정한다.

LLM은 제외(normal=true)할 때 Code가 원장에서 다시 계산할 수 있는 근거(claims)를 내야 한다.
검산을 통과하지 못한 행은 재질문하고, 끝내 실패하면 제외하지 않고 포함한다.
"""

from __future__ import annotations

from typing import Any

from ..claims import verify_claim
from ..facts import LedgerIndex
from ..schema import CLAIM_TYPES, RowDecision, TriageDraft
from .models import JudgeBatch, JudgeOutcome, LLMCall, Unit, UnitDecision
from .text_signals import LLM

# 판정 그룹별로 근거로 쓸 수 있는 사실 유형
ALLOWED_CLAIMS = {
    "revenue_collection.accuracy": ("amount_ratio_to_others", "same_field_count", "field_value", "unit_price_cv"),
    "acquisition_payment.occurrence": ("amount_cv", "active_months", "txn_count", "field_value", "same_field_count"),
}
TXN_CLAIMS = {"days_to_closing", "ship_lag_days", "amount", "amount_ratio_to_others", "field_value", "same_field_count"}


def row_text(unit: Unit, index: LedgerIndex, max_lines: int = 8) -> str:
    txns = [index.by_id[t] for t in unit.txn_ids]
    text = index.row_text(unit.unit_id, unit.ledger, unit.counterparty_code, txns, max_lines)
    return text + "".join(f"\n  사유 [{s.code}] {s.fact}" for s in unit.signals)


def build_prompt(batch: JudgeBatch, units: dict[str, Unit], index: LedgerIndex, cfg: dict[str, Any]) -> str:
    prompts = cfg["prompts"]
    claim_types = "\n".join(f"- {k}: {CLAIM_TYPES[k]}" for k in ALLOWED_CLAIMS.get(batch.group, ()))
    feedback = "\n".join(f"- {uid}: " + " / ".join(errs) for uid, errs in batch.feedback.items()) or "(없음)"
    table = "\n".join(row_text(units[uid], index) for uid in batch.unit_ids)
    head = prompts["judge"][batch.group].replace("{closing_date}", index.closing.isoformat())
    rules = (prompts["judge_rules"].replace("{claim_types}", claim_types).replace("{feedback}", feedback)
             .replace("{table}", table))
    return f"{head.strip()}\n\n{rules.strip()}"


def verify_decision(d: RowDecision, unit: Unit, group: str, index: LedgerIndex) -> list[str]:
    errors: list[str] = []
    if not d.fact.strip():
        errors.append("fact가 비어 있습니다.")
    if not d.normal:
        return errors
    if not d.claims:
        return errors + ["normal=true면 claims에 근거 사실을 쓰세요."]
    allowed = ALLOWED_CLAIMS.get(group, ())
    cited: set[str] = set()
    for i, c in enumerate(d.claims):
        if c.type not in allowed:
            errors.append(f"claims[{i}] 이 판정에 쓸 수 없는 유형 '{c.type}' (가능: {list(allowed)})")
            continue
        problem = verify_claim(c, index, unit.ledger, unit.counterparty_code)
        if problem:
            errors.append(f"claims[{i}] 검산 불일치 — {problem}")
        cited |= {c.txn_id} if c.type in TXN_CLAIMS and c.txn_id else set(c.txn_ids)
    txn_level = any(c.type in TXN_CLAIMS for c in d.claims)
    if txn_level and not cited & set(unit.txn_ids):
        errors.append(f"걸린 전표 {unit.txn_ids[:5]} 중 하나 이상을 claims의 txn_id로 쓰세요.")
    return errors


def max_output_tokens(cfg: dict[str, Any], rows: int) -> int:
    llm_cfg = cfg["llm"]
    return llm_cfg.get("output_tokens_base", 800) + llm_cfg["output_tokens_per_row"] * rows


def judge(batch: JudgeBatch, units: dict[str, Unit], index: LedgerIndex, cfg: dict[str, Any], llm: LLM | None,
          budget_left: int) -> tuple[JudgeOutcome, list[LLMCall]]:
    outcome = JudgeOutcome(batch=batch)
    if batch.group not in cfg["prompts"]["judge"]:
        outcome.failed = {uid: [f"판정 기준이 없는 그룹 '{batch.group}'"] for uid in batch.unit_ids}
        return outcome, []
    if llm is None or budget_left <= 0:
        why = "LLM 없음" if llm is None else "토큰 예산 소진"
        outcome.failed = {uid: [why] for uid in batch.unit_ids}
        return outcome, []
    llm_cfg = cfg["llm"]
    effort = llm_cfg["effort"] if batch.attempt == 1 else llm_cfg["retry_effort"]
    draft, call = llm.parse(f"judge:{batch.batch_id}:{batch.attempt}", cfg["prompts"]["system"],
                            build_prompt(batch, units, index, cfg), TriageDraft, effort,
                            max_output_tokens=max_output_tokens(cfg, len(batch.unit_ids)))
    if draft is None:
        outcome.failed = {uid: [f"출력 형식 오류: {call.error}"] for uid in batch.unit_ids}
        return outcome, [call]
    seen: dict[str, RowDecision] = {}
    for d in draft.decisions:
        rid = d.row_id.strip()
        if rid in batch.unit_ids and rid not in seen:
            seen[rid] = d
    for uid in batch.unit_ids:
        d = seen.get(uid)
        if d is None:
            outcome.failed[uid] = ["이 행의 판정이 없습니다."]
            continue
        errors = verify_decision(d, units[uid], batch.group, index)
        if errors:
            outcome.failed[uid] = errors
            continue
        priority = min((s.priority for s in units[uid].signals if s.effect == "llm"), default="Medium",
                       key={"High": 0, "Medium": 1, "Low": 2}.__getitem__)
        outcome.accepted[uid] = UnitDecision(
            unit_id=uid, outcome="exclude" if d.normal else "include", decided_by="AI",
            priority=priority, reason=d.fact, claims=d.claims if d.normal else [])
    return outcome, [call]


def plan_retries(outcomes: list[JudgeOutcome], max_retries: int) -> tuple[list[JudgeBatch], dict[str, UnitDecision]]:
    """모든 판정 결과에서 단위별 최신 상태를 계산한다. 재질문할 배치와, 끝내 실패해 포함할 단위를 돌려준다."""
    accepted: set[str] = {uid for o in outcomes for uid in o.accepted}
    latest: dict[str, tuple[int, JudgeBatch, list[str]]] = {}
    for o in outcomes:
        for uid, errs in o.failed.items():
            if uid in accepted:
                continue
            if uid not in latest or o.batch.attempt > latest[uid][0]:
                latest[uid] = (o.batch.attempt, o.batch, errs)
    retry: dict[tuple[str, int], JudgeBatch] = {}
    final_fail: dict[str, UnitDecision] = {}
    for uid, (attempt, batch, errs) in latest.items():
        no_retry = any(e in ("LLM 없음", "토큰 예산 소진") or e.startswith("판정 기준이 없는") for e in errs)
        if attempt <= max_retries and not no_retry:
            key = (batch.group, attempt + 1)
            if key not in retry:
                retry[key] = JudgeBatch(batch_id=f"{batch.group}#retry{attempt}", group=batch.group, unit_ids=[],
                                        attempt=attempt + 1)
            retry[key].unit_ids.append(uid)
            retry[key].feedback[uid] = errs
        else:
            final_fail[uid] = UnitDecision(unit_id=uid, outcome="include", decided_by="AI", priority="Medium",
                                           reason="LLM 판정이 검산을 통과하지 못해 제외하지 않음",
                                           judgment_failed=True, errors=errs)
    return list(retry.values()), final_fail
