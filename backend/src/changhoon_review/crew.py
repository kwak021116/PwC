from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, TypeVar

import yaml
from crewai import Agent, Crew, Process, Task
from dotenv import load_dotenv
from pydantic import BaseModel

from llm_runtime import crewai_max_iter, make_crewai_llm

from .controls import calculation_checks, deterministic_control_checks, evidence_checks
from .models import (
    AccountingReviewDraft,
    AgentReviewResponse,
    ControlAgentFindings,
    ControlCheck,
    ControlReferenceRepair,
    ControlReviewResult,
    ReviewPackage,
    stage2_finding_id,
)

ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = ROOT / "backend" / "config"
AGENT_CONFIG_DIR = CONFIG_DIR / "agent34"
T = TypeVar("T", bound=BaseModel)


def _load_yaml(filename: str) -> dict[str, Any]:
    with (AGENT_CONFIG_DIR / filename).open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _json(value: Any) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, indent=2, default=str)


def _run_task(agent_key: str, task_key: str, output_model: type[T], inputs: dict[str, Any],
              verbose: bool = False) -> T:
    load_dotenv(ROOT / ".env", override=True)
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY가 없습니다. 창훈/.env에 키를 설정한 뒤 실행하세요.")

    config = _load_yaml("agents.yaml")[agent_key]
    task_config = _load_yaml("tasks.yaml")[task_key]
    agent = Agent(config=config, llm=make_crewai_llm("subgraph"), allow_delegation=False,
                  max_iter=crewai_max_iter("subgraph"), verbose=verbose)
    task = Task(config=task_config, agent=agent, output_pydantic=output_model)
    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=verbose)
    result = crew.kickoff(inputs=inputs)
    if isinstance(result.pydantic, output_model):
        return result.pydantic
    if result.raw:
        return output_model.model_validate_json(result.raw)
    raise ValueError(f"{task_key}가 구조화된 결과를 반환하지 않았습니다.")


NO_STANDARDS = "제공된 회계기준·사례 검색 결과 없음. 이 검수 항목은 적용하지 않는다."
NO_REVISION = "없음. 첫 작성이다."


def _clip(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def standards_json(references: list[dict] | None) -> str:
    """RAG 결과(graph/rag.py의 references)를 3·4번 프롬프트용으로 줄인다. 결과가 없거나 실패면 NO_STANDARDS."""
    refs = references or []
    clauses = [{"조항": f"K-IFRS 제{r['기준서']}호 문단 {r['문단범위']}" if r.get("기준서") != "개념체계"
                else f"개념체계 문단 {r['문단범위']}", "소제목": r.get("소제목"), "판정": r.get("판정"),
                "판정_이유": _clip(r.get("이유"), 200), "본문": _clip(r.get("본문"), 500)}
               for r in refs if r.get("type") == "clause"]
    cases = [{"사례": r.get("id"), "유형": r.get("유형"), "제목": _clip(r.get("title"), 80), "판정": r.get("판정"),
              "판정_이유": _clip(r.get("이유"), 200), "관련기준서": r.get("관련기준서"),
              "결론": _clip(r.get("결론"), 400), "판단_이유": _clip(r.get("판단_이유"), 300)}
             for r in refs if r.get("type") == "case"]
    if not clauses and not cases:
        return NO_STANDARDS
    summary = next((r for r in refs if r.get("type") == "summary"), {})
    return _json({"검색_요약": {"직접_조항_있음": summary.get("direct_clause_found"),
                             "직접_사례_있음": summary.get("direct_case_found"), "메모": summary.get("note")},
                  "조항": clauses, "사례": cases})


def _accounting_input(package: ReviewPackage, revision: dict | None = None) -> dict[str, str]:
    evidence = package.evidence_review
    with open(ROOT / "backend" / "config" / "evidence_rules.yaml", encoding="utf-8") as file:
        policies = yaml.safe_load(file).get("review_policies", {})
    case_payload = package.case.model_dump(mode="json")
    for index, finding in enumerate(case_payload.get("findings", []), start=1):
        finding["finding_id"] = stage2_finding_id(package.case.case_id, index)
    return {
        "evidence_policy_json": _json(policies.get(evidence.review_type, {})),
        "case_json": _json(case_payload),
        "evidence_json": _json({
            "status": evidence.status,
            "review_type": evidence.review_type,
            "requirements": evidence.requirements,
            "references": evidence.references,
            "conditions": evidence.conditions,
            "missing_items": evidence.missing_items,
            "notes": evidence.notes,
        }),
        "calculation_json": _json(package.calculation),
        "closing_date": package.closing_date.isoformat(),
        "revision_json": _revision_json(revision),
    }


def _revision_json(revision: dict | None) -> str:
    """다시 쓸 때 3번에 주는 입력: 직전 초안, 4번 수정 요청·기준 피드백, 피드백이 가리킬 수 있는 조항 본문."""
    if not revision:
        return NO_REVISION
    control = revision.get("control")
    draft = revision.get("draft")
    standards = standards_json(revision.get("references"))
    return _json({
        "직전_초안": {k: getattr(draft, k, None) for k in ("risk", "evidence", "status", "issue", "opinion", "action")}
        if draft is not None else None,
        "4번_수정_요청": list(getattr(control, "rework_requests", []) or []),
        "4번_기준_피드백": list(getattr(control, "standards_feedback", []) or []),
        "회계기준_사례_검색_결과": standards if standards != NO_STANDARDS else None,
    })


def _pending_draft(package: ReviewPackage) -> AccountingReviewDraft:
    """Hard stop for insufficient evidence: never ask an LLM to guess a conclusion."""
    case = package.case
    missing = package.evidence_review.missing_items or package.evidence_review.notes
    missing_text = " · ".join(missing) if missing else "필수 계약조건 또는 통제 이전 근거"
    issue = case.perspective or case.selection_reason or "검토 쟁점 확인 필요"
    return AccountingReviewDraft(
        case_id=case.case_id,
        risk="Not Assessed",
        evidence="Insufficient",
        status="Pending",
        issue=issue,
        opinion=(f"현재 Evidence 자료가 불충분하여 회계 결론을 내리지 않았습니다. "
                 f"확인되지 않은 항목: {missing_text}."),
        action=f"추가자료 요청: {missing_text}",
        basis_references=[],
        uncertainties=[f"자료 부족으로 미판단: {missing_text}"],
        accountant_decision_required=True,
    )


def run_accounting_review(package: ReviewPackage, verbose: bool = False, *,
                          revision: dict | None = None) -> AccountingReviewDraft:
    """Agent03: Stage 2-4 handoff를 읽고 회계사 검토 의견 초안을 작성.

    revision: 4번 피드백으로 다시 쓸 때 {"draft": 직전 초안, "control": 4번 결과, "references": RAG 결과}.
    """
    if package.evidence_review.status != "Sufficient":
        return _pending_draft(package)
    draft = _run_task(
        "accounting_review_agent",
        "accounting_review_task",
        AccountingReviewDraft,
        _accounting_input(package, revision),
        verbose,
    )
    return _apply_disposition_safeguards(package, draft)


def _apply_disposition_safeguards(
    package: ReviewPackage, draft: AccountingReviewDraft
) -> AccountingReviewDraft:
    """Apply narrow action cleanup rules to verified accounting-review drafts."""
    updates: dict[str, Any] = {}
    adjustments = list(draft.policy_adjustments)
    evidence = package.evidence_review
    completed_calcs = [item for item in package.calculation.results if item.status == "Completed"]
    # A closed, evidence-backed routine maintenance case must not ask for a
    # journal entry or a further accounting decision in its action.
    requirements_satisfied = bool(evidence.requirements) and all(item.satisfied for item in evidence.requirements)
    maintenance_limit_met = any(
        item.status == "Completed"
        and item.operation == "sum_transactions"
        and item.inputs.get("condition_met") is True
        for item in completed_calcs
    )
    if (
        evidence.review_type == "maintenance_limit"
        and requirements_satisfied
        and maintenance_limit_met
        and draft.status == "Closed"
        and draft.risk == "Low"
        and re.search(r"회계처리|분개|최종\s*(?:판단|결정|확인)|승인", draft.action)
    ):
        updates["action"] = "추가 조치 없음. 계약 범위와 작업완료 증빙, 원장 금액이 확인됐고 계약 한도 이내입니다."
        updates["accountant_decision_required"] = False
        updates["remaining_accounting_questions"] = []
        updates["uncertainties"] = []
        adjustments.append("필수 유지보수 근거와 한도 이내 계산이 확인되어 Closed 상태와 일치하도록 Action을 정리")

    if not updates:
        return draft
    updates["policy_adjustments"] = list(dict.fromkeys(adjustments))
    return draft.model_copy(update=updates)


def _control_input(package: ReviewPackage, draft: AccountingReviewDraft,
                   code_checks: list[ControlCheck], references: list[dict] | None = None) -> dict[str, str]:
    allowed_reference_ids = sorted(
        {ref.reference_id for ref in package.evidence_review.references}
        | {row.calculation_id for row in package.calculation.results}
    )
    return {
        **_accounting_input(package),
        "draft_json": _json(draft),
        "deterministic_checks_json": _json(code_checks),
        "allowed_reference_ids_json": _json(allowed_reference_ids),
        "standards_json": standards_json(references),
    }


def _direct_conflict(review: str, references: list[dict] | None) -> bool:
    """4번의 충돌 주장(standards_review)이 검색 결과의 '직접' 조항을 문단 번호로 짚었는지."""
    from atech_review.graph import rag

    direct = [r for r in references or [] if r.get("type") == "clause" and r.get("판정") == "직접"]
    return any(rag.covers(r, c) for c in rag.cited(review or "") for r in direct)


def run_control_review(package: ReviewPackage, draft: AccountingReviewDraft,
                       verbose: bool = False, *, references: list[dict] | None = None) -> ControlReviewResult:
    """Agent04 semantic review plus Python checks for evidence, calculations and state invariants.

    references: RAG 결과(조항·사례). 있으면 의견을 기준에 비추어 검수하고 3번에 줄 기준 피드백을 만든다.
    """
    code_checks = [
        *evidence_checks(package.evidence_review, package.case),
        *calculation_checks(package.calculation, package),
        *deterministic_control_checks(package, draft),
    ]
    task_inputs = _control_input(package, draft, code_checks, references)
    has_standards = task_inputs["standards_json"] != NO_STANDARDS
    ai = _run_task(
        "control_review_agent",
        "control_review_task",
        ControlAgentFindings,
        task_inputs,
        verbose,
    )
    standards_feedback = list(dict.fromkeys(ai.standards_feedback)) if has_standards else []
    conflict = has_standards and ai.standards_conflict and _direct_conflict(ai.standards_review, references)
    if has_standards and ai.standards_conflict and not conflict:
        # 충돌 주장이 '직접' 조항으로 확인되지 않으면 검수 실패 대신 3번이 보완할 의견으로만 넘긴다
        standards_feedback = list(dict.fromkeys([*standards_feedback, ai.standards_review]))
        standards_message = "충돌 주장이 검색 결과의 '직접' 조항으로 확인되지 않아 보완 의견으로 넘깁니다: " \
            + (ai.standards_review or "(근거 없음)")
    else:
        standards_message = ai.standards_review or "검색된 기준·사례와 어긋나는 결론이 없습니다."

    allowed_reference_ids = {
        ref.reference_id for ref in package.evidence_review.references
    } | {row.calculation_id for row in package.calculation.results}
    required_reference_ids = {
        ref.reference_id for ref in draft.basis_references
    } | {
        reference_id
        for item in draft.finding_assessments
        for reference_id in [*item.evidence_reference_ids, *item.calculation_ids]
    }
    invalid_reference_ids = set(ai.reviewed_reference_ids) - allowed_reference_ids
    missing_reference_ids = required_reference_ids - set(ai.reviewed_reference_ids)
    if invalid_reference_ids or missing_reference_ids:
        # Retry exactly once and only for the reference list; semantic findings remain unchanged.
        repaired = _run_task(
            "control_review_agent",
            "reference_id_repair_task",
            ControlReferenceRepair,
            {
                **task_inputs,
                "invalid_reference_ids_json": _json(sorted(invalid_reference_ids)),
                "required_reference_ids_json": _json(sorted(required_reference_ids)),
                "current_reference_ids_json": _json(ai.reviewed_reference_ids),
            },
            verbose,
        )
        ai = ai.model_copy(update={"reviewed_reference_ids": repaired.reviewed_reference_ids})

    invalid_reference_ids = set(ai.reviewed_reference_ids) - allowed_reference_ids
    missing_reference_ids = required_reference_ids - set(ai.reviewed_reference_ids)

    ai_checks = [
        ControlCheck(
            code="AI_OPINION_GROUNDED",
            label="의견이 제공된 근거에 기반하는지",
            passed=ai.opinion_supported and not ai.unsupported_claims,
            message=(ai.opinion_review or "Agent04 의견 근거 검수"),
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_ACCOUNTING_REASONING",
            label="회계 검토 관점과 결론의 연결",
            passed=ai.accounting_reasoning_supported,
            message=ai.accounting_reasoning_review,
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_FINDING_RESOLUTION_SUPPORTED",
            label="Stage 2 경고별 해소 판단의 근거 확인",
            passed=ai.finding_resolution_supported,
            message=ai.finding_resolution_review,
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_DISPOSITION_SUPPORTED",
            label="Risk·Evidence·Status 판단의 적절성 및 과잉 Review 확인",
            passed=ai.disposition_supported,
            message=ai.disposition_review,
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_NORMAL_TRANSACTION",
            label="정상거래 종결 근거 확인",
            passed=(ai.normal_treatment_supported if draft.status == "Closed" else True),
            message=(ai.normal_treatment_review if draft.status == "Closed" else "정상거래 Closed 주장이 없어 해당 점검은 적용하지 않습니다."),
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_REVIEWED_REFERENCES_VALID",
            label="Agent04가 실제 근거 ID를 검토했는지",
            passed=not invalid_reference_ids and not missing_reference_ids,
            message="Agent04 검수 근거 ID가 입력 자료, Agent03 의견 및 finding 판단 근거와 연결됩니다."
            if not invalid_reference_ids and not missing_reference_ids
            else (
                "근거 ID 수정 1회 후에도 검증 실패. "
                f"허용되지 않은 ID={sorted(invalid_reference_ids)}, "
                f"누락된 Agent03 인용 ID={sorted(missing_reference_ids)}"
            ),
            references=ai.reviewed_reference_ids,
        ),
        ControlCheck(
            code="AI_STANDARDS_CONSISTENT",
            label="회계기준·공개 사례에 비춘 판단 검수",
            passed=not conflict,
            message=standards_message if has_standards
            else "회계기준·사례 검색 결과가 없어 이 점검은 적용하지 않습니다.",
            references=[],
        ),
    ]
    checks = [*code_checks, *ai_checks]
    # None means that the check could not be performed. Do not silently convert it to Pass.
    failures = [check for check in checks if check.passed is not True]
    return ControlReviewResult(
        case_id=package.case.case_id,
        disposition="Rework" if failures else "Pass",
        checks=checks,
        rework_requests=[f"{check.label}: {check.message}" for check in failures],
        standards_feedback=[f for f in standards_feedback if f],
        accountant_handoff_summary=ai.accountant_handoff_summary,
        accountant_approval_required=not failures and draft.status == "Review",
    )


def run_review_package(package: ReviewPackage, verbose: bool = False) -> AgentReviewResponse:
    """Run Agent03 then Agent04 and produce an API/UI-ready case result."""
    draft = run_accounting_review(package, verbose)
    control = run_control_review(package, draft, verbose)
    passed = control.disposition == "Pass"
    status = draft.status

    if not passed:
        human_decision = "Awaiting"
        processing_state = "Rework"
        allowed = ["AddEvidence", "CreateRequest"]
    elif status == "Closed":
        human_decision = "NotRequired"
        processing_state = "Completed"
        allowed = []
    elif status == "Pending":
        human_decision = "Awaiting"
        processing_state = "WaitingHuman"
        # The pending accounting opinion itself cannot be approved; materials may be requested or added.
        allowed = ["AddEvidence", "CreateRequest"]
    else:
        human_decision = "Awaiting"
        processing_state = "WaitingHuman"
        allowed = ["Approve", "Reject", "AddEvidence", "CreateRequest"]

    return AgentReviewResponse(
        run_id=package.run_id,
        case_id=package.case.case_id,
        case_version=package.case_version,
        case=package.case,
        accounting_review=draft,
        control_review=control,
        human_decision=human_decision,
        processing_state=processing_state,
        allowed_actions=allowed,
    )
