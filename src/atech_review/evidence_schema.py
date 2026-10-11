"""To-Be 3 Evidence Review와 Pending에 사용하는 출력 구조."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Scalar = str | int | float | bool
ParameterValue = Scalar | list[Scalar]
EvidenceStatus = Literal["Sufficient", "Insufficient"]
WorkflowStatus = Literal["ReadyForCalculation", "Pending"]
ReviewType = Literal["cutoff", "annual_rebate", "maintenance_limit", "evidence_only"]
RequirementKey = Literal[
    "reference_date",
    "transfer_condition",
    "condition_satisfied_date",
    "contract_period",
    "threshold",
    "rate",
    "contract_limit",
    "work_nature",
    "work_scope_match",
    "completed_work_amounts",
    "completion_evidence",
]

# One shared policy for Stage 3 sufficiency and downstream Agent03/04 controls.
# Keep this as evidence criteria; docs_to_check are only retrieval suggestions.
REQUIRED_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "cutoff": ("reference_date", "transfer_condition", "condition_satisfied_date"),
    "annual_rebate": ("contract_period", "threshold", "rate"),
    "maintenance_limit": (
        "contract_limit",
        "work_nature",
        "work_scope_match",
        "completed_work_amounts",
        "completion_evidence",
    ),
    "evidence_only": (),
}


class DocumentPage(BaseModel):
    page: int = Field(ge=1)
    text: str
    read_error: str | None = None


class DocumentRecord(BaseModel):
    document_id: str = Field(min_length=1)
    file_name: str = Field(min_length=1)
    pages: list[DocumentPage] = Field(default_factory=list)
    read_error: str | None = None
    match_reasons: list[str] = Field(default_factory=list)


class EvidenceFinding(BaseModel):
    fact_name: str = Field(min_length=1)
    value: Scalar
    unit: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    page: int = Field(ge=1)
    quote: str = Field(min_length=1)


class EvidenceRequirement(BaseModel):
    key: RequirementKey
    satisfied: bool
    source_fact_names: list[str] = Field(default_factory=list)
    missing_item: str | None = None

    @model_validator(mode="after")
    def validate_evidence(self) -> EvidenceRequirement:
        if self.satisfied:
            if not self.source_fact_names or self.missing_item is not None:
                raise ValueError("충족 requirement에는 출처 finding만 필요합니다.")
        elif not (self.missing_item or "").strip():
            raise ValueError("미충족 requirement에는 missing_item이 필요합니다.")
        return self


class CalculationParameter(BaseModel):
    name: str = Field(min_length=1)
    value: ParameterValue
    source_fact_name: str = Field(min_length=1)


class CalculationRequest(BaseModel):
    method: str = Field(min_length=1)
    parameters: list[CalculationParameter] = Field(min_length=1)


class EvidenceCaseDraft(BaseModel):
    case_id: str = Field(min_length=1)
    review_type: ReviewType
    requirements: list[EvidenceRequirement] = Field(default_factory=list)
    evidence_status: EvidenceStatus
    workflow_status: WorkflowStatus
    risk: Literal["Not Assessed"] | None = None
    linked_documents: list[str] = Field(default_factory=list)
    findings: list[EvidenceFinding] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    request_reason: str | None = None
    calculation_request: CalculationRequest | None = None
    warnings: list[str] = Field(default_factory=list)


class EvidenceBatchDraft(BaseModel):
    results: list[EvidenceCaseDraft]


class EvidenceReviewResult(BaseModel):
    case_id: str = Field(min_length=1)
    counterparty_code: str = Field(min_length=1)
    counterparty_name: str = Field(min_length=1)
    perspective: str = Field(min_length=1)
    processing_status: Literal["Completed", "Failed"]
    review_type: ReviewType | None = None
    requirements: list[EvidenceRequirement] = Field(default_factory=list)
    evidence_status: EvidenceStatus | None = None
    workflow_status: WorkflowStatus | None = None
    risk: Literal["Not Assessed"] | None = None
    linked_documents: list[str] = Field(default_factory=list)
    findings: list[EvidenceFinding] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    request_reason: str | None = None
    calculation_request: CalculationRequest | None = None
    warnings: list[str] = Field(default_factory=list)
    failure_reason: str | None = None

    @model_validator(mode="after")
    def validate_state(self) -> EvidenceReviewResult:
        if self.processing_status == "Failed":
            if not (self.failure_reason or "").strip():
                raise ValueError("Failed 결과에는 failure_reason이 필요합니다.")
            if any((self.review_type, self.evidence_status, self.workflow_status, self.calculation_request)):
                raise ValueError("Failed 결과에는 업무 판단이나 계산 요청을 넣을 수 없습니다.")
            return self
        if self.review_type is None or self.evidence_status is None or self.workflow_status is None:
            raise ValueError("Completed 결과에는 검토 유형과 상태가 필요합니다.")
        if self.evidence_status == "Insufficient":
            if self.workflow_status != "Pending" or self.risk != "Not Assessed":
                raise ValueError("Insufficient는 Not Assessed / Pending 이어야 합니다.")
            if not self.missing_items or not (self.request_reason or "").strip() or self.calculation_request:
                raise ValueError("Pending에는 누락자료·요청사유만 필요하고 계산 요청은 둘 수 없습니다.")
        elif self.workflow_status != "ReadyForCalculation" or self.risk is not None or not self.calculation_request:
            raise ValueError("Sufficient는 ReadyForCalculation 및 계산 요청이 필요합니다.")
        return self


class PendingRequestDraft(BaseModel):
    case_id: str
    counterparty_code: str
    counterparty_name: str
    review_type: ReviewType
    status: Literal["Draft"] = "Draft"
    required_items: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1)

    @classmethod
    def from_result(cls, result: EvidenceReviewResult) -> PendingRequestDraft:
        if result.workflow_status != "Pending" or result.review_type is None:
            raise ValueError("Pending 결과만 요청 초안으로 변환할 수 있습니다.")
        return cls(
            case_id=result.case_id,
            counterparty_code=result.counterparty_code,
            counterparty_name=result.counterparty_name,
            review_type=result.review_type,
            required_items=result.missing_items,
            reason=result.request_reason or "",
        )
