"""To-Be 2 — Transaction Screening: 모집단(Code) → 사실 점검(Code) → 가지치기(AI) → 검산(Code) → Case.

2-1 모집단 [Code]     교과서적 분석 절차(추세·Cut-off·파레토·반복 패턴·신규 거래처, analytics.py)를 원장 전체에
                      같은 방식으로 적용해 관점 × 거래처 단위의 모집단을 만든다. 모든 기준값은 settings.yaml에 있다.
2-2 사실 점검 [Code]  행마다 checklist.yaml의 사실을 계산한다. 원장으로 설명할 수 없는 사실(prunable: false)이 있으면
                      AI에게 보내지 않고 바로 넘긴다 (재현율 보장).
    가지치기 [AI]     나머지 행만 한 번에 보내 '확실히 정상'인지 묻는다. 정상이면 근거 사실을 쓰고 제외한다 (정밀도).
2-3 검산 [Code]       제외 근거 사실을 원장에서 재계산하고, 틀린 행만 다시 묻는다. 끝내 틀리면 제외하지 않는다.
결과는 Case(관점 × 거래처 × 확인할 전표) 단위로 3단계(Evidence Review)에 넘긴다.
"""

from __future__ import annotations

from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import BaseModel

from .analytics import build_population
from .claims import fact_check, verify_claim
from .config import load_yaml
from .facts import LedgerIndex
from .llm import make_llm
from .schema import (
    CLAIM_TYPES,
    PERSPECTIVE_CODES,
    Case,
    CaseTransaction,
    NormalizedData,
    NotSelected,
    Population,
    RowDecision,
    RowRecord,
    ScopeRow,
    ScreeningContext,
    ScreeningResult,
    TriageDraft,
)

PRIORITY = {"High": 0, "Medium": 1, "Low": 2}
# 프롬프트에 보여 줄 근거 사실 유형 (제외 근거로 쓰는 평소 대비 사실만. 검산은 CLAIM_TYPES 전체를 지원)
PROMPT_CLAIM_TYPES = ("amount_ratio_to_others", "same_field_count", "field_value")


# ── 공통 실행 ─────────────────────────────────────────────────────────
class Usage:
    """LLM 사용량 합계."""

    def __init__(self) -> None:
        self.totals: dict[str, int] = {}

    def add(self, crew: Crew) -> None:
        for k, v in (crew.usage_metrics.model_dump().items() if crew.usage_metrics else []):
            if isinstance(v, int):
                self.totals[k] = self.totals.get(k, 0) + v


def _run_task(task_key: str, output_model: type[BaseModel], inputs: dict[str, Any], llm_cfg: dict[str, Any],
              usage: Usage, verbose: bool) -> BaseModel:
    agent = Agent(
        config=load_yaml("agents.yaml")["transaction_screening_agent"],
        llm=make_llm(llm_cfg),
        allow_delegation=False,
        max_iter=llm_cfg.get("max_iter", 12),
        verbose=verbose,
    )
    task = Task(config=load_yaml("tasks.yaml")[task_key], agent=agent, output_pydantic=output_model)
    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=verbose)
    out = crew.kickoff(inputs=inputs)
    usage.add(crew)
    return out.pydantic if isinstance(out.pydantic, output_model) else output_model.model_validate_json(out.raw)


# ── 사실 점검 ─────────────────────────────────────────────────────────
def load_checklist() -> list[dict[str, Any]]:
    items = load_yaml("checklist.yaml")["items"]
    for c in items:
        c["check"] = " ".join(c["check"].split()).replace("{tolerance}", f"{c.get('tolerance', 0):.0%}")
    return items


def fact_hits(checklist: list[dict[str, Any]], txn_ids: list[str], index: LedgerIndex, ledger: str,
              code: str, peers: list[tuple[str, str]] | None = None) -> dict[str, str]:
    """사실 점검 항목 중 해당하는 것 → 근거 사실 (점검표 순서). peers는 같은 표의 다른 거래처."""
    hits = {}
    for c in checklist:
        fact = fact_check(c, txn_ids, index, ledger, code, peers)
        if fact:
            hits[c["code"]] = fact
    return hits


def decided_by_code(row: ScopeRow, checklist: list[dict[str, Any]]) -> bool:
    """원장으로 설명할 수 없는 사실(prunable: false)이 있으면 Code가 넘기기로 확정한다."""
    return any(not c["prunable"] for c in checklist if c["code"] in row.facts)


def priority_of(row: ScopeRow, checklist: list[dict[str, Any]]) -> str:
    levels = [c["priority"] for c in checklist if c["code"] in row.facts]
    return min(levels, key=PRIORITY.__getitem__) if levels else "Low"


# ── 2-1 모집단 → 판정 표 ──────────────────────────────────────────────
def build_rows(population: Population, index: LedgerIndex, max_lines: int = 8) -> list[ScopeRow]:
    """모집단 단위마다 한 행: 거래처 연간 개요, 걸린 전표와 평소 대비, 분석 절차 근거, 필드 분포, 사실 점검."""
    checklist = load_checklist()
    rows = []
    for n, item in enumerate(population.items, 1):
        row_id = f"R{n:03d}"
        txns = [index.by_id[t] for t in item.txn_ids]
        text = f"[{row_id}] 관점: {item.perspective}\n"
        text += index.row_text(row_id, item.ledger, item.counterparty_code, txns, max_lines).split("] ", 1)[1]
        text += "".join(f"\n  분석 절차 [{f.technique}] {f.description}" for f in item.findings)
        peers = [(i.ledger, i.counterparty_code) for i in population.items
                 if i.perspective == item.perspective and i is not item]
        hits = fact_hits(checklist, item.txn_ids, index, item.ledger, item.counterparty_code, peers)
        if hits:
            text += "\n  Code 점검: " + " · ".join(hits.values())
        rows.append(ScopeRow(row_id=row_id, perspective=item.perspective, ledger=item.ledger,
                             counterparty_code=item.counterparty_code, counterparty_name=item.counterparty_name,
                             txn_ids=item.txn_ids, findings=item.findings, facts=hits, text=text))
    return rows


# ── 2-2 가지치기 + 2-3 검산 ───────────────────────────────────────────
def check_row(d: RowDecision, row: ScopeRow, index: LedgerIndex) -> list[str]:
    """AI 판정 1행을 검산한다. 제외(normal=true)할 때만 근거 사실이 필요하고, Code가 원장에서 다시 계산한다.
    Code 점검이 특정 전표를 지적한 행은 그 전표에 대한 근거 사실이 있어야 제외할 수 있다."""
    errors: list[str] = []
    if not d.fact.strip():
        errors.append("fact가 비어 있습니다.")
    if d.normal and not d.claims:
        errors.append("normal=true면 claims에 근거 사실을 쓰세요.")
    flagged = [t for t in row.txn_ids if any(t in fact for fact in row.facts.values())]
    cited = {c.txn_id for c in d.claims} | {t for c in d.claims for t in c.txn_ids}
    if d.normal and flagged and not cited & set(flagged):
        errors.append(f"Code 점검이 지적한 전표 {flagged}가 평소 거래로 설명되는 근거를 claims에 쓰세요.")
    for i, c in enumerate(d.claims):
        problem = verify_claim(c, index, row.ledger, row.counterparty_code)
        if problem:
            errors.append(f"claims[{i}] 검산 불일치 — {problem}")
    return errors


def run_triage(rows: list[ScopeRow], ctx: ScreeningContext, index: LedgerIndex, llm_cfg: dict[str, Any],
               scr_cfg: dict[str, Any], usage: Usage, verbose: bool) -> list[RowRecord]:
    """가지치기 대상 행을 chunk_size행씩 묻고, 검산에 실패한 행만 다시 묻는다."""
    by_id = {r.row_id: r for r in rows}
    accepted: dict[str, RowDecision] = {}
    last_errors: dict[str, list[str]] = {}
    claim_types = "\n".join(f"- {k}: {CLAIM_TYPES[k]}" for k in PROMPT_CLAIM_TYPES)
    for _ in range(1 + scr_cfg["row_retries"]):
        pending = [rid for rid in by_id if rid not in accepted]
        for start in range(0, len(pending), scr_cfg["chunk_size"]):
            ids = pending[start:start + scr_cfg["chunk_size"]]
            feedback = "\n".join(f"- {rid}: " + " / ".join(last_errors[rid]) for rid in ids if rid in last_errors)
            inputs = {"closing_date": ctx.closing_date.isoformat(), "claim_types": claim_types,
                      "table": "\n".join(by_id[rid].text for rid in ids), "feedback": feedback or "(없음)"}
            try:
                draft = _run_task("triage_task", TriageDraft, inputs, llm_cfg, usage, verbose)
            except Exception as e:  # noqa: BLE001
                for rid in ids:
                    last_errors[rid] = [f"출력 형식 오류: {str(e)[:200]}"]
                continue
            for d in draft.decisions:
                rid = d.row_id.strip()
                if rid not in ids or rid in accepted:
                    continue
                errs = check_row(d, by_id[rid], index)
                if errs:
                    last_errors[rid] = errs
                else:
                    accepted[rid] = d
                    last_errors.pop(rid, None)
            for rid in ids:
                if rid not in accepted and rid not in last_errors:
                    last_errors[rid] = ["이 행의 판정이 없습니다."]
    return [RowRecord(row=r, decided_by="AI", decision=accepted.get(rid),
                      errors=[] if rid in accepted else last_errors.get(rid, []))
            for rid, r in by_id.items()]


# ── Code 후처리: Case 단위 결과 ───────────────────────────────────────
def _case_txn(index: LedgerIndex, txn_id: str) -> CaseTransaction:
    t = index.by_id[txn_id]
    return CaseTransaction(txn_id=t.txn_id, date=t.date, amount=t.amount, counterparty_name=t.counterparty_name,
                           item_name=t.item_name, account_name=t.account_name, ship_date=t.ship_date,
                           memo=t.memo, source=t.source)


def merge_identical_transaction_cases(cases: list[Case]) -> list[Case]:
    """같은 원장·거래처·전표를 여러 선별 관점이 중복 선택하면 한 Case로 묶는다.

    서로 다른 전표 집합이나 거래처/원장은 합치지 않는다. 병합한 Case에는 모든
    분석 절차 finding과 확인자료를 보존하고, 주 관점은 우선순위와 코드 순으로 고정한다.
    """
    groups: dict[tuple[str, str, tuple[str, ...]], list[Case]] = {}
    for case in cases:
        key = (case.ledger, case.counterparty_code, tuple(sorted(case.txn_ids)))
        groups.setdefault(key, []).append(case)

    merged: list[Case] = []
    for group in groups.values():
        if len(group) == 1:
            merged.append(group[0])
            continue
        group.sort(key=lambda case: (PRIORITY[case.review_priority], PERSPECTIVE_CODES[case.perspective], case.case_id))
        primary = group[0]
        perspectives = list(dict.fromkeys(case.perspective for case in group))
        findings = []
        seen_findings: set[str] = set()
        for case in group:
            for finding in case.findings:
                key_json = finding.model_dump_json()
                if key_json not in seen_findings:
                    seen_findings.add(key_json)
                    findings.append(finding)
        facts = {f"{case.perspective}:{key}": value for case in group for key, value in case.facts.items()}
        merged.append(primary.model_copy(update={
            "findings": findings,
            "facts": facts,
            "selection_reason": "동일 전표가 복수 분석 관점에서 선택됨: " + " / ".join(perspectives)
                                 + " · " + " / ".join(case.selection_reason for case in group),
            "docs_to_check": list(dict.fromkeys(doc for case in group for doc in case.docs_to_check)),
            "decided_by": "Code" if any(case.decided_by == "Code" for case in group) else "AI",
            "review_priority": min((case.review_priority for case in group), key=PRIORITY.__getitem__),
            "judgment_failed": any(case.judgment_failed for case in group),
            "failure_reasons": list(dict.fromkeys(reason for case in group for reason in case.failure_reasons)),
        }))
    return merged


def finalize(population: Population, records: list[RowRecord], ctx: ScreeningContext, data: NormalizedData,
             index: LedgerIndex) -> ScreeningResult:
    """판정 결과를 Case로 정리하고, 동일 원장·거래처·전표 집합의 중복 관점은 근거를 보존해 합친다."""
    checklist = load_checklist()
    cases: list[Case] = []
    not_selected: list[NotSelected] = []
    for r in records:
        row, d = r.row, r.decision
        if r.decided_by == "AI" and d is not None and d.normal:
            not_selected.append(NotSelected(
                perspective=row.perspective, ledger=row.ledger, counterparty_code=row.counterparty_code,
                counterparty_name=row.counterparty_name, txn_ids=row.txn_ids, findings=row.findings,
                facts=row.facts, reason=d.fact, claims=d.claims))
            continue
        failed = r.decided_by == "AI" and d is None  # 검산을 끝내 통과하지 못함 → 제외하지 않고 남김
        if r.decided_by == "Code":
            reason = "원장으로 설명할 수 없는 사실 — " + " / ".join(row.facts.values())
        elif failed:
            reason = "AI 판정이 검산을 통과하지 못해 제외하지 않음"
        else:
            reason = d.fact
        priority = priority_of(row, checklist)
        txns = [_case_txn(index, t) for t in row.txn_ids]
        cases.append(Case(
            case_id=f"SCR-{PERSPECTIVE_CODES[row.perspective]}-{row.counterparty_code}",
            perspective=row.perspective,
            findings=row.findings,
            ledger=row.ledger,
            counterparty_code=row.counterparty_code,
            counterparty_name=row.counterparty_name,
            txn_ids=row.txn_ids,
            transactions=txns,
            total_amount=sum(t.amount for t in txns),
            period_from=txns[0].date,
            period_to=txns[-1].date,
            decided_by=r.decided_by,
            facts=row.facts,
            selection_reason=reason,
            docs_to_check=list(dict.fromkeys(x for f in row.findings for x in f.docs)),
            review_priority="Medium" if failed and priority == "Low" else priority,
            judgment_failed=failed,
            failure_reasons=r.errors if failed else [],
        ))

    cases = merge_identical_transaction_cases(cases)
    cases.sort(key=lambda c: (PRIORITY[c.review_priority], -c.total_amount, c.case_id))
    not_selected.sort(key=lambda x: (x.perspective, x.counterparty_code))
    return ScreeningResult(
        closing_date=ctx.closing_date,
        diagnostics=population.diagnostics,
        cases=cases,
        not_selected=not_selected,
        stats={
            "total_transactions": len(data.sales) + len(data.expenses),
            "total_counterparties": sum(len(p) for p in index.profiles.values()),
            "population_units": len(population.items),
            "population_counterparties": len({(i.ledger, i.counterparty_code) for i in population.items}),
            "decided_by_code": sum(r.decided_by == "Code" for r in records),
            "sent_to_ai": sum(r.decided_by == "AI" for r in records),
            "pruned_by_ai": len(not_selected),
            "cases": len(cases),
            "counterparties_with_cases": len({(c.ledger, c.counterparty_code) for c in cases}),
            "judgment_failed": sum(c.judgment_failed for c in cases),
            "linked_transactions": len({t for c in cases for t in c.txn_ids}),
        },
    )


def run_population(ctx: ScreeningContext, data: NormalizedData, scr_cfg: dict[str, Any]) -> Population:
    """2-1만 실행 (LLM 호출 없음)."""
    return build_population(data, LedgerIndex(data, ctx), scr_cfg["procedures"])


def run_screening(ctx: ScreeningContext, data: NormalizedData, llm_cfg: dict[str, Any], scr_cfg: dict[str, Any],
                  verbose: bool = False):
    index = LedgerIndex(data, ctx)
    usage = Usage()
    checklist = load_checklist()

    population = build_population(data, index, scr_cfg["procedures"])
    rows = build_rows(population, index)
    code_rows = [r for r in rows if decided_by_code(r, checklist)]
    ai_rows = [r for r in rows if not decided_by_code(r, checklist)]
    print(f"    [모집단] {len(rows)}개 단위 → Code 확정 {len(code_rows)} · AI 가지치기 대상 {len(ai_rows)}", flush=True)

    records = [RowRecord(row=r, decided_by="Code") for r in code_rows]
    if ai_rows:
        records += run_triage(ai_rows, ctx, index, llm_cfg, scr_cfg, usage, verbose)
    pruned = sum(1 for r in records if r.decision and r.decision.normal)
    failed = sum(1 for r in records if r.decided_by == "AI" and r.decision is None)
    print(f"    [가지치기] {len(ai_rows)}곳 중 제외 {pruned}곳" + (f" · 검산 실패로 남김 {failed}곳" if failed else ""),
          flush=True)
    records.sort(key=lambda r: r.row.row_id)
    result = finalize(population, records, ctx, data, index)
    return result, population, records, usage.totals
