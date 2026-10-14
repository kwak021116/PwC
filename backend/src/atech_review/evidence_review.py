"""To-Be 3 CrewAI Evidence Review와 규칙 기반 검증 게이트."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import ValidationError

from .config import load_yaml
from .document_reader import format_document_bundle
from .evidence_schema import (
    CalculationParameter,
    CalculationRequest,
    DocumentRecord,
    EvidenceBatchDraft,
    EvidenceCaseDraft,
    EvidenceFinding,
    EvidenceRequirement,
    EvidenceReviewResult,
    REQUIRED_REQUIREMENTS,
)
from .llm import make_llm
from .schema import Case

ReviewRunner = Callable[[dict[str, Any]], tuple[EvidenceBatchDraft, dict[str, int]]]

def case_payload_for_agent(case: Case) -> dict[str, Any]:
    payload = case.model_dump(mode="json")
    for transaction in payload["transactions"]:
        transaction.pop("source", None)
    return payload


def parse_evidence_output(raw: str) -> EvidenceBatchDraft:
    text = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    return EvidenceBatchDraft.model_validate_json(fenced.group(1) if fenced else text)


def _quote_key(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value).casefold()
    return "".join(char for char in normalized if char.isalnum())


def quote_matches_page(quote: str, page_text: str) -> bool:
    quote_key, page_key = _quote_key(quote), _quote_key(page_text)
    return len(quote_key) >= 4 and quote_key in page_key


def _excerpt_candidates(page_text: str) -> list[str]:
    lines = [" ".join(line.split()) for line in page_text.splitlines() if line.strip()]
    candidates = list(lines)
    for width in (2, 3):
        candidates.extend("\n".join(lines[index : index + width]) for index in range(len(lines) - width + 1))
    return candidates


def _calendar_date(value: object) -> tuple[int, int, int] | None:
    parts = re.findall(r"\d+", str(value))
    if len(parts) < 3 or len(parts[0]) != 4:
        return None
    year, month, day = (int(part) for part in parts[:3])
    return (year, month, day) if 1 <= month <= 12 and 1 <= day <= 31 else None


def _value_matches_excerpt(value: Any, excerpt: str) -> bool:
    if (value_date := _calendar_date(value)) is not None and value_date == _calendar_date(excerpt):
        return True
    value_key, excerpt_key = _quote_key(str(value)), _quote_key(excerpt)
    if len(value_key) >= 4 and (not value_key.isdigit() or len(value_key) >= 6) and value_key in excerpt_key:
        return True
    try:
        normalized = Decimal(str(value))
    except InvalidOperation:
        normalized = None
    if normalized is not None and Decimal("0") < abs(normalized) <= Decimal("1"):
        percentage = normalized * 100
        if percentage == percentage.to_integral() and f"{int(percentage)}%" in excerpt:
            return True
    value_numbers = re.findall(r"\d+", str(value))
    excerpt_numbers = re.findall(r"\d+", excerpt)
    return len(value_numbers) >= 2 and all(number in excerpt_numbers for number in value_numbers)


def _find_source_excerpt(quote: str, value: Any, page_text: str) -> str | None:
    quote_key = _quote_key(quote)
    ranked = sorted(
        _excerpt_candidates(page_text),
        key=lambda candidate: SequenceMatcher(None, quote_key, _quote_key(candidate)).ratio(),
        reverse=True,
    )
    for candidate in ranked:
        similarity = SequenceMatcher(None, quote_key, _quote_key(candidate)).ratio()
        if _value_matches_excerpt(value, candidate) or similarity >= 0.72:
            return candidate
    return None


def anchor_batch_quotes(batch: EvidenceBatchDraft, documents: list[DocumentRecord]) -> EvidenceBatchDraft:
    """Agent의 요약 인용을 값·유사도가 맞는 PDF 원문 발췌로 재고정한다."""
    documents_by_id = {document.document_id: document for document in documents}
    for draft in batch.results:
        for finding in draft.findings:
            document = documents_by_id.get(finding.document_id)
            page = next((item for item in document.pages if item.page == finding.page), None) if document else None
            if page is None or quote_matches_page(finding.quote, page.text):
                continue
            excerpt = _find_source_excerpt(finding.quote, finding.value, page.text)
            if excerpt is not None:
                finding.quote = excerpt
                draft.warnings.append(f"{finding.fact_name}: Agent 요약 인용문을 PDF 원문으로 재고정")
    return batch


def document_review_cues(documents: list[DocumentRecord]) -> dict[str, list[str]]:
    """PDF 원문에 있는 검토 유형 단서를 찾아 Agent의 증빙 추출 누락을 점검한다."""
    document_text = _quote_key(" ".join(page.text for document in documents for page in document.pages))
    rules = load_yaml("evidence_rules.yaml").get("review_type_cues", {})
    matched: dict[str, list[str]] = {}
    for review_type, cues in rules.items():
        terms = [cue for cue in cues if (cue_key := _quote_key(cue)) and cue_key in document_text]
        if terms:
            matched[review_type] = terms
    return matched


def _warnings(case: Case, draft: EvidenceCaseDraft | None = None) -> list[str]:
    warnings = list(draft.warnings if draft else [])
    if case.judgment_failed:
        warnings.extend(["2단계 AI 판정이 검산을 통과하지 못한 Case", *case.failure_reasons])
    return list(dict.fromkeys(warnings))


def validate_requirements(draft: EvidenceCaseDraft) -> list[str]:
    expected = REQUIRED_REQUIREMENTS[draft.review_type]
    actual = [requirement.key for requirement in draft.requirements]
    errors: list[str] = []
    if set(actual) != set(expected) or len(actual) != len(set(actual)):
        errors.append(f"필수 requirement 불일치: expected={list(expected)}, actual={actual}")
    finding_names = {finding.fact_name for finding in draft.findings}
    for requirement in draft.requirements:
        unsourced = set(requirement.source_fact_names) - finding_names
        if unsourced:
            errors.append(f"[{requirement.key}] 출처 finding이 없음: {sorted(unsourced)}")
    if draft.review_type == "maintenance_limit":
        scope_requirement = next(
            (item for item in draft.requirements if item.key == "work_scope_match"), None
        )
        if scope_requirement is not None and scope_requirement.satisfied:
            required_scope_facts = {"contract_work_scope", "completed_work_scope"}
            if not required_scope_facts.issubset(set(scope_requirement.source_fact_names)):
                errors.append(
                    "[work_scope_match] requirement는 contract_work_scope와 completed_work_scope를 출처로 연결해야 합니다."
                )
            by_name: dict[str, list[EvidenceFinding]] = {}
            for finding in draft.findings:
                by_name.setdefault(finding.fact_name, []).append(finding)
            contract_scopes = by_name.get("contract_work_scope", [])
            completed_scopes = by_name.get("completed_work_scope", [])
            amounts = by_name.get("completed_work_amounts", [])
            line_pattern = re.compile(r"\bLine\s*[-#]?\s*(\d+)\b", re.IGNORECASE)
            contract_lines = {
                line
                for finding in contract_scopes
                for line in line_pattern.findall(f"{finding.value} {finding.quote}")
            }
            completed_lines: list[str] = []
            for finding in completed_scopes:
                lines = line_pattern.findall(f"{finding.value} {finding.quote}")
                if len(lines) != 1:
                    errors.append(
                        "[work_scope_match] 각 완료보고서에서 Line 번호 하나를 확인해야 합니다."
                    )
                else:
                    completed_lines.append(lines[0])
                if not any(
                    amount.document_id == finding.document_id and amount.page == finding.page
                    for amount in amounts
                ):
                    errors.append(
                        f"[work_scope_match] {finding.document_id} p.{finding.page}의 작업범위와 금액이 같은 보고서 페이지에서 연결되지 않습니다."
                    )
            if not contract_lines:
                errors.append("[work_scope_match] 계약서의 Line/설비별 작업범위 인용이 없습니다.")
            if not completed_scopes or len(completed_scopes) != len(amounts):
                errors.append(
                    "[work_scope_match] 각 완료 작업금액과 대응하는 작업범위 finding이 필요합니다."
                )
            if len(completed_lines) != len(set(completed_lines)):
                errors.append("[work_scope_match] 완료보고서에서 같은 Line이 중복 확인됩니다.")
            outside_contract = sorted(set(completed_lines) - contract_lines)
            if outside_contract:
                errors.append(
                    "[work_scope_match] 계약서에 없는 Line이 완료보고서에 있습니다: "
                    + ", ".join(outside_contract)
                )
    return errors


def _cutoff_transfer_source_error(
    draft: EvidenceCaseDraft, document_by_id: dict[str, DocumentRecord]
) -> str | None:
    """Require the transfer rule to come from contractual terms, not a shipping event."""
    if draft.review_type != "cutoff":
        return None
    requirement = next((item for item in draft.requirements if item.key == "transfer_condition"), None)
    if requirement is None or not requirement.satisfied:
        return None

    findings = {item.fact_name: item for item in draft.findings}
    term_pattern = re.compile(
        r"(?:인도\s*조건|납품\s*완료|검수\s*(?:완료|승인|조건)|인수\s*(?:완료|조건)|"
        r"통제\s*이전|소유권\s*이전|위험\s*이전|control\s+(?:transfers|passes)|"
        r"title\s+passes|delivery\s+is\s+complete|customer\s+acceptance|"
        r"(?:incoterms?\s*)?(?:EXW|FCA|CPT|CIP|DAP|DPU|DDP|FAS|FOB|CFR|CIF)\b)",
        re.IGNORECASE,
    )
    for fact_name in requirement.source_fact_names:
        finding = findings.get(fact_name)
        document = document_by_id.get(finding.document_id) if finding else None
        if finding is None or document is None or not term_pattern.search(finding.quote):
            return (
                "[transfer_condition] 선적일이 아니라 계약상 인도·검수·통제 이전 조건을 적은 "
                "원문 인용이 필요합니다."
            )
    return None


def normalize_requirements_for_review_type(draft: EvidenceCaseDraft) -> EvidenceCaseDraft:
    """필수 requirement가 완비된 경우에만 다른 검토 유형의 추가 항목을 제거한다."""
    expected = REQUIRED_REQUIREMENTS[draft.review_type]
    by_key = {requirement.key: requirement for requirement in draft.requirements}
    if (
        len(by_key) != len(draft.requirements)
        or not set(expected).issubset(by_key)
        or len(draft.requirements) == len(expected)
    ):
        return draft
    extras = [requirement.key for requirement in draft.requirements if requirement.key not in expected]
    return draft.model_copy(
        deep=True,
        update={
            "requirements": [by_key[key] for key in expected],
            "warnings": [*draft.warnings, f"검토 유형과 무관한 requirement 제거: {', '.join(extras)}"],
        },
    )


def normalize_calculation_request(draft: EvidenceCaseDraft) -> EvidenceCaseDraft:
    """4단계가 원장에서 집계하는 값은 제외하고, 계약 근거 파라미터만 전달한다."""
    if draft.review_type != "maintenance_limit" or draft.workflow_status != "ReadyForCalculation":
        return draft
    requirement = next((item for item in draft.requirements if item.key == "contract_limit"), None)
    fact_name = requirement.source_fact_names[0] if requirement and len(requirement.source_fact_names) == 1 else None
    finding = next((item for item in draft.findings if item.fact_name == fact_name), None)
    if finding is None or isinstance(finding.value, bool) or not isinstance(finding.value, int):
        return draft
    request = CalculationRequest(
        method="maintenance_limit",
        parameters=[
            CalculationParameter(name="limit_krw", value=finding.value, source_fact_name=finding.fact_name)
        ],
    )
    if draft.calculation_request == request:
        return draft
    return draft.model_copy(
        deep=True,
        update={
            "calculation_request": request,
            "warnings": [*draft.warnings, "유지보수 계산 요청을 4단계 원장 집계 형식으로 재고정"],
        },
    )


def apply_pending_gate(draft: EvidenceCaseDraft) -> EvidenceCaseDraft:
    """필수 근거 하나라도 빠지면 추측·계산을 중단한다."""
    missing = [item.missing_item for item in draft.requirements if not item.satisfied and item.missing_item]
    if draft.review_type == "evidence_only":
        missing = draft.missing_items or ["관련 계약·증빙"]
    if missing:
        return draft.model_copy(
            deep=True,
            update={
                "evidence_status": "Insufficient",
                "workflow_status": "Pending",
                "risk": "Not Assessed",
                "missing_items": list(dict.fromkeys(missing)),
                "request_reason": draft.request_reason or "필수 requirement 근거가 부족하여 계산을 중단했습니다.",
                "calculation_request": None,
            },
        )

    # For supported review types, sufficiency is determined by the explicit
    # requirements above. A missing optional docs_to_check item must not turn an
    # otherwise complete evidence package into Pending or block calculation.
    expected = REQUIRED_REQUIREMENTS.get(draft.review_type, ())
    actual_keys = [item.key for item in draft.requirements]
    requirements_complete = (
        draft.review_type != "evidence_only"
        and len(actual_keys) == len(set(actual_keys))
        and set(actual_keys) == set(expected)
        and all(item.satisfied for item in draft.requirements)
    )
    if not requirements_complete:
        return draft

    optional_missing = list(dict.fromkeys(item for item in draft.missing_items if item.strip()))
    warnings = list(draft.warnings)
    if optional_missing:
        warnings.append(
            "필수 requirement 외 확인자료(비차단): " + ", ".join(optional_missing)
        )
    if draft.request_reason:
        warnings.append("필수 증빙 기준과 별도로 제시된 요청 사유(비차단): " + draft.request_reason)
    return draft.model_copy(
        deep=True,
        update={
            "evidence_status": "Sufficient",
            "workflow_status": "ReadyForCalculation",
            "risk": None,
            "missing_items": [],
            "request_reason": None,
            "warnings": list(dict.fromkeys(warnings)),
        },
    )


def enforce_cutoff_evidence_chain(draft: EvidenceCaseDraft) -> EvidenceCaseDraft:
    """통제 이전 조건이 없으면 선적일 등을 조건 충족일로 인정하지 않는다.

    계약이 정한 통제 이전 조건을 모르면 어떤 날짜가 그 조건을 충족한 날인지 알 수 없다.
    따라서 B/L·출고일·선적일은 참고 사실로 보존하되, Cut-off 계산의 조건 충족일 근거로는 쓰지 않는다.
    """
    if draft.review_type != "cutoff":
        return draft
    requirements = {item.key: item for item in draft.requirements}
    transfer = requirements.get("transfer_condition")
    if transfer is not None and transfer.satisfied:
        expected = REQUIRED_REQUIREMENTS["cutoff"]
        condition = requirements.get("condition_satisfied_date")
        if (
            set(requirements) == set(expected)
            and all(requirements[key].satisfied for key in expected)
            and condition is not None
            and len(condition.source_fact_names) == 1
        ):
            source_fact_name = condition.source_fact_names[0]
            finding = next((item for item in draft.findings if item.fact_name == source_fact_name), None)
            if (
                finding is not None
                and isinstance(finding.value, str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", finding.value)
            ):
                return draft.model_copy(
                    deep=True,
                    update={
                        "evidence_status": "Sufficient",
                        "workflow_status": "ReadyForCalculation",
                        "risk": None,
                        "missing_items": [],
                        "request_reason": None,
                        "calculation_request": CalculationRequest(
                            method="cutoff_exposure",
                            parameters=[
                                CalculationParameter(
                                    name="condition_satisfied_date",
                                    value=finding.value,
                                    source_fact_name=source_fact_name,
                                )
                            ],
                        ),
                    },
                )
        return draft

    condition_missing = "계약상 통제 이전 조건에 따른 고객 인수·검수 등 조건 충족일"
    transfer_missing = "공급계약서의 인수·검수·통제 이전 조건"
    revised: list[EvidenceRequirement] = []
    for requirement in draft.requirements:
        if requirement.key == "transfer_condition" and requirement.satisfied:
            revised.append(requirement)
        elif requirement.key == "transfer_condition":
            revised.append(
                EvidenceRequirement(key="transfer_condition", satisfied=False, missing_item=transfer_missing)
            )
        elif requirement.key == "condition_satisfied_date":
            revised.append(
                EvidenceRequirement(key="condition_satisfied_date", satisfied=False, missing_item=condition_missing)
            )
        else:
            revised.append(requirement)
    return apply_pending_gate(
        draft.model_copy(
            deep=True,
            update={
                "requirements": revised,
                "request_reason": "계약상 통제 이전 조건을 확인할 수 없어 선적일만으로 조건 충족일을 판단할 수 없습니다.",
                "warnings": [
                    *draft.warnings,
                    "통제 이전 조건 미확인: 선적일을 조건 충족일로 인정하지 않고 Pending 처리",
                ],
            },
        )
    )


def normalize_supported_review_type(draft: EvidenceCaseDraft) -> EvidenceCaseDraft:
    """완전한 연간 리베이트 근거를 올바른 검토 유형으로 재고정한다."""
    by_name = {finding.fact_name.casefold(): finding for finding in draft.findings}
    period = by_name.get("contract_period") or by_name.get("annual_contract_period")
    threshold = (
        by_name.get("threshold_krw")
        or by_name.get("annual_rebate_threshold")
        or by_name.get("threshold")
    )
    rate = by_name.get("rate") or by_name.get("annual_rebate_rate")
    if not (period and threshold and rate):
        if draft.review_type != "evidence_only":
            return draft
        document_keys = {
            "".join(character for character in document.casefold() if character.isalnum())
            for document in draft.linked_documents
        }
        shipping_terms = ("billoflading", "commercialinvoice", "packinglist")
        if not any(term in document for document in document_keys for term in shipping_terms):
            return draft
        missing = [
            "계약상 기간귀속 기준일",
            "공급계약서의 인수·검수·통제 이전 조건",
            "계약상 통제 이전 조건에 따른 고객 인수·검수 등 조건 충족일",
        ]
        return draft.model_copy(
            deep=True,
            update={
                "review_type": "cutoff",
                "requirements": [
                    EvidenceRequirement(key="reference_date", satisfied=False, missing_item=missing[0]),
                    EvidenceRequirement(key="transfer_condition", satisfied=False, missing_item=missing[1]),
                    EvidenceRequirement(
                        key="condition_satisfied_date", satisfied=False, missing_item=missing[2]
                    ),
                ],
                "evidence_status": "Insufficient",
                "workflow_status": "Pending",
                "risk": "Not Assessed",
                "findings": [],
                "missing_items": missing,
                "request_reason": "선적서류만으로 계약상 기간귀속 및 통제 이전 조건을 확인할 수 없습니다.",
                "calculation_request": None,
                "warnings": [
                    *draft.warnings,
                    "선적서류만 연결된 evidence_only 결과를 cutoff Pending으로 재고정",
                ],
            },
        )
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", str(period.value))
    if len(dates) != 2 or isinstance(threshold.value, bool) or not isinstance(threshold.value, int):
        return draft
    if isinstance(rate.value, bool) or not isinstance(rate.value, int | float):
        return draft

    def finding(source: EvidenceFinding, name: str, value: str | int | float) -> EvidenceFinding:
        return EvidenceFinding(
            fact_name=name,
            value=value,
            unit="ISO_DATE" if name.endswith("date") else source.unit,
            document_id=source.document_id,
            page=source.page,
            quote=source.quote,
        )

    canonical = [
        finding(period, "contract_start_date", dates[0]),
        finding(period, "contract_end_date", dates[1]),
        finding(threshold, "threshold_krw", threshold.value),
        finding(rate, "rate", rate.value),
    ]
    return draft.model_copy(
        deep=True,
        update={
            "review_type": "annual_rebate",
            "requirements": [
                EvidenceRequirement(
                    key="contract_period",
                    satisfied=True,
                    source_fact_names=["contract_start_date", "contract_end_date"],
                ),
                EvidenceRequirement(key="threshold", satisfied=True, source_fact_names=["threshold_krw"]),
                EvidenceRequirement(key="rate", satisfied=True, source_fact_names=["rate"]),
            ],
            "evidence_status": "Sufficient",
            "workflow_status": "ReadyForCalculation",
            "risk": None,
            "findings": canonical,
            "missing_items": [],
            "request_reason": None,
            "calculation_request": CalculationRequest(
                method="annual_rebate",
                parameters=[
                    CalculationParameter(
                        name="contract_start_date", value=dates[0], source_fact_name="contract_start_date"
                    ),
                    CalculationParameter(
                        name="contract_end_date", value=dates[1], source_fact_name="contract_end_date"
                    ),
                    CalculationParameter(name="threshold_krw", value=threshold.value, source_fact_name="threshold_krw"),
                    CalculationParameter(name="rate", value=rate.value, source_fact_name="rate"),
                ],
            ),
        },
    )


def _completed_result(case: Case, draft: EvidenceCaseDraft) -> EvidenceReviewResult:
    return EvidenceReviewResult(
        case_id=case.case_id,
        counterparty_code=case.counterparty_code,
        counterparty_name=case.counterparty_name,
        perspective=case.perspective,
        processing_status="Completed",
        review_type=draft.review_type,
        requirements=draft.requirements,
        evidence_status=draft.evidence_status,
        workflow_status=draft.workflow_status,
        risk=draft.risk,
        linked_documents=draft.linked_documents,
        findings=draft.findings,
        missing_items=draft.missing_items,
        request_reason=draft.request_reason,
        calculation_request=draft.calculation_request,
        warnings=_warnings(case, draft),
    )


def _failed_result(case: Case, documents: list[DocumentRecord], reason: str) -> EvidenceReviewResult:
    return EvidenceReviewResult(
        case_id=case.case_id,
        counterparty_code=case.counterparty_code,
        counterparty_name=case.counterparty_name,
        perspective=case.perspective,
        processing_status="Failed",
        linked_documents=[document.document_id for document in documents],
        warnings=_warnings(case),
        failure_reason=reason,
    )


def _cutoff_pending_fallback(
    case: Case, documents: list[DocumentRecord], closing_date: Any, failure_reason: str
) -> EvidenceReviewResult | None:
    """Fail safely as Pending when shipping records exist but contract terms do not."""
    if case.ledger != "AR" or not any(token in (case.perspective or "") for token in ("연말", "해외", "기간귀속")):
        return None
    try:
        close = closing_date if hasattr(closing_date, "year") else date.fromisoformat(str(closing_date))
        txn_dates = [date.fromisoformat(str(row.date)) for row in case.transactions]
    except (TypeError, ValueError):
        return None
    if not txn_dates or min(abs((close - day).days) for day in txn_dates) > 7:
        return None

    names = " ".join(document.file_name.casefold() for document in documents)
    shipping_present = any(token in names for token in ("billoflading", "packinglist", "commercialinvoice", "선적", "운송장"))
    contract_present = any(token in names for token in ("contract", "agreement", "계약서", "매출계약"))
    if not shipping_present or contract_present:
        return None

    missing = [
        "계약상 적용되는 결산 기준일 또는 기준기간",
        "계약서상 수익 인식 기준(인도·검수·통제 이전 조건)",
        "계약 조건을 충족한 날짜를 확인할 인수·검수 또는 통제 이전 증빙",
    ]
    return EvidenceReviewResult(
        case_id=case.case_id,
        counterparty_code=case.counterparty_code,
        counterparty_name=case.counterparty_name,
        perspective=case.perspective,
        processing_status="Completed",
        review_type="cutoff",
        requirements=[
            EvidenceRequirement(key="reference_date", satisfied=False, missing_item=missing[0]),
            EvidenceRequirement(key="transfer_condition", satisfied=False, missing_item=missing[1]),
            EvidenceRequirement(key="condition_satisfied_date", satisfied=False, missing_item=missing[2]),
        ],
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        linked_documents=[document.document_id for document in documents],
        missing_items=missing,
        request_reason=(
            "운송·출고 자료만으로는 계약상 수익 인식 조건과 조건 충족일을 판정할 수 없습니다. "
            "계약서 및 인수·검수/통제 이전 증빙을 요청합니다. "
            f"(Stage 3 구조화 출력 검증 실패 후 안전 보류: {failure_reason[:240]})"
        ),
        warnings=["Agent 출력 검증 실패로 인해 계약 인도조건 미확인 Case를 Pending으로 안전 보류했습니다."],
    )


def validate_batch(batch: EvidenceBatchDraft, cases: list[Case], documents: list[DocumentRecord]) -> list[str]:
    expected_ids = {case.case_id for case in cases}
    drafts = {draft.case_id: draft for draft in batch.results}
    errors: list[str] = []
    if len(drafts) != len(batch.results) or set(drafts) != expected_ids:
        errors.append("입력 Case와 Agent 결과의 Case ID가 일치하지 않습니다.")
    document_by_id = {document.document_id: document for document in documents}
    for draft in batch.results:
        errors.extend(f"[{draft.case_id}] {error}" for error in validate_requirements(draft))
        transfer_source_error = _cutoff_transfer_source_error(draft, document_by_id)
        if transfer_source_error:
            errors.append(f"[{draft.case_id}] {transfer_source_error}")
        for finding in draft.findings:
            document = document_by_id.get(finding.document_id)
            if document is None or finding.document_id not in draft.linked_documents:
                errors.append(f"[{draft.case_id}] finding의 문서 연결이 올바르지 않습니다: {finding.fact_name}")
                continue
            page = next((item for item in document.pages if item.page == finding.page), None)
            if page is None or not quote_matches_page(finding.quote, page.text):
                errors.append(f"[{draft.case_id}] PDF 원문 인용을 확인할 수 없습니다: {finding.fact_name}")
        try:
            _completed_result(next(case for case in cases if case.case_id == draft.case_id), draft)
        except (StopIteration, ValidationError) as exc:
            errors.append(f"[{draft.case_id}] 상태 검증 실패: {exc}")
    return errors


def _make_runner(llm_cfg: dict[str, Any], verbose: bool) -> ReviewRunner:
    def run(inputs: dict[str, Any]) -> tuple[EvidenceBatchDraft, dict[str, int]]:
        agent = Agent(
            config=load_yaml("evidence_agents.yaml")["evidence_review_agent"],
            llm=make_llm(llm_cfg),
            tools=[],
            allow_delegation=False,
            max_iter=llm_cfg.get("max_iter", 12),
            verbose=verbose,
        )
        task = Task(config=load_yaml("evidence_tasks.yaml")["evidence_review_task"], agent=agent)
        crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=verbose)
        output = crew.kickoff(inputs=inputs)
        usage = crew.usage_metrics.model_dump() if crew.usage_metrics else {}
        return parse_evidence_output(output.raw), {key: value for key, value in usage.items() if isinstance(value, int)}

    return run


def review_case_group(
    cases: list[Case],
    documents: list[DocumentRecord],
    closing_date: Any,
    llm_cfg: dict[str, Any],
    verbose: bool = False,
    runner: ReviewRunner | None = None,
) -> tuple[list[EvidenceReviewResult], dict[str, int]]:
    call = runner or _make_runner(llm_cfg, verbose)
    feedback, usage, last_errors, batch = "(없음)", {}, [], None
    review_cues = document_review_cues(documents)
    policies = load_yaml("evidence_rules.yaml").get("review_policies", {})
    relevant_types = set(review_cues) | {"evidence_only"}
    if not review_cues:
        relevant_types.update(
            "maintenance_limit" if case.ledger == "AP" else "cutoff" for case in cases
        )
    relevant_policies = {key: value for key, value in policies.items() if key in relevant_types}
    output_schema = EvidenceBatchDraft.model_json_schema()
    output_schema["$defs"]["EvidenceCaseDraft"]["properties"]["case_id"]["enum"] = [
        case.case_id for case in cases
    ]
    output_schema["$defs"]["EvidenceFinding"]["properties"]["document_id"]["enum"] = [
        document.document_id for document in documents
    ]
    for _ in range(2):
        inputs = {
            "closing_date": closing_date.isoformat(),
            "allowed_document_ids_json": json.dumps([item.document_id for item in documents], ensure_ascii=False),
            "document_review_cues_json": json.dumps(review_cues, ensure_ascii=False),
            "evidence_policy_json": json.dumps(relevant_policies, ensure_ascii=False),
            "output_schema": json.dumps(output_schema, ensure_ascii=False),
            "cases_json": json.dumps([case_payload_for_agent(case) for case in cases], ensure_ascii=False),
            "documents_text": format_document_bundle(documents),
            "feedback": feedback,
        }
        try:
            batch, called_usage = call(inputs)
            for key, value in called_usage.items():
                usage[key] = usage.get(key, 0) + value
            batch.results = [
                enforce_cutoff_evidence_chain(
                    normalize_calculation_request(
                        apply_pending_gate(
                            normalize_requirements_for_review_type(normalize_supported_review_type(item))
                        )
                    )
                )
                for item in batch.results
            ]
            batch = anchor_batch_quotes(batch, documents)
            last_errors = validate_batch(batch, cases, documents)
        except Exception as exc:  # noqa: BLE001
            last_errors, batch = [f"Agent 실행 또는 JSON 검증 실패: {exc}"], None
        if batch is not None and not last_errors:
            by_id = {item.case_id: item for item in batch.results}
            return [_completed_result(case, by_id[case.case_id]) for case in cases], usage
        feedback = "다음 오류를 고쳐 전체 Case를 다시 작성하세요:\n- " + "\n- ".join(last_errors)
    reason = " / ".join(last_errors) or "Evidence Review 검증 실패"
    results = []
    for case in cases:
        fallback = _cutoff_pending_fallback(case, documents, closing_date, reason)
        results.append(fallback or _failed_result(case, documents, reason))
    return results, usage
