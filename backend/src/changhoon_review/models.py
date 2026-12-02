from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EvidenceStatus = Literal["Sufficient", "Insufficient", "Not Assessed"]
WorkStatus = Literal["Review", "Pending", "Closed"]


class TransactionInput(BaseModel):
    """One Stage 1/2 ledger row carried into the Stage 5/6 handoff."""

    model_config = ConfigDict(extra="allow")

    txn_id: str
    date: str
    amount: int
    ledger: Literal["AR", "AP"] | None = None
    counterparty_code: str | None = None
    counterparty_name: str | None = None
    item_name: str | None = None
    account_name: str | None = None
    memo: str | None = None
    ship_date: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)


class CaseInput(BaseModel):
    """Stage 2 Case. Extra Stage 2 fields are preserved for the LLM context."""

    model_config = ConfigDict(extra="allow")

    case_id: str
    perspective: str
    ledger: Literal["AR", "AP"]
    counterparty_code: str
    counterparty_name: str
    transactions: list[TransactionInput] = Field(min_length=1)
    txn_ids: list[str] = Field(min_length=1)
    total_amount: int
    period_from: str | None = None
    period_to: str | None = None
    selection_reason: str | None = None
    docs_to_check: list[str] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    facts: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def transaction_ids_are_consistent(self) -> CaseInput:
        rows = [t.txn_id for t in self.transactions]
        if len(rows) != len(set(rows)):
            raise ValueError("Case.transactions에 중복 txn_id가 있습니다.")
        if len(self.txn_ids) != len(set(self.txn_ids)):
            raise ValueError("Case.txn_ids에 중복 전표가 있습니다.")
        if set(rows) != set(self.txn_ids):
            raise ValueError("Case.transactions와 Case.txn_ids는 같은 거래를 포함해야 합니다.")
        if self.total_amount != sum(t.amount for t in self.transactions):
            raise ValueError("Case.total_amount가 Case.transactions 합계와 다릅니다.")
        return self


def stage2_finding_id(case_id: str, index: int) -> str:
    """Stable trace ID for a Stage 2 finding within one Case payload (1-based)."""
    return f"{case_id}:F{index:02d}"


class EvidenceReference(BaseModel):
    """Stage 3 result for one specific source location."""

    reference_id: str
    file_id: str | None = None
    filename: str = Field(min_length=1)
    kind: Literal["PDF", "XLSX"] = "PDF"
    page_number: int | None = None
    sheet: str | None = None
    row: int | None = None
    section: str | None = None
    quote: str = Field(min_length=1)
    summary: str
    # Untrusted extraction context; original-source validation still uses filename + location.
    source_text: str | None = None

    @field_validator("page_number", "row")
    @classmethod
    def positive_location(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("근거 위치는 1 이상이어야 합니다.")
        return value

    @model_validator(mode="after")
    def has_source_location(self) -> EvidenceReference:
        if self.kind == "PDF" and self.page_number is None:
            raise ValueError("PDF Evidence에는 page_number가 필요합니다.")
        if self.kind == "XLSX" and (not self.sheet or self.row is None):
            raise ValueError("XLSX Evidence에는 sheet와 row가 필요합니다.")
        return self


class ExtractedCondition(BaseModel):
    condition_id: str
    name: str
    value: str
    interpretation: str
    evidence_reference_ids: list[str] = Field(min_length=1)


class EvidenceRequirementInput(BaseModel):
    """Stage 3's explicit required-evidence decision, carried into Agents03/04."""

    key: str
    satisfied: bool
    evidence_reference_ids: list[str] = Field(default_factory=list)
    missing_item: str | None = None


class EvidenceReviewInput(BaseModel):
    """Stage 3 output. This Agent does not locate or invent source documents."""

    status: EvidenceStatus
    review_type: Literal["cutoff", "annual_rebate", "maintenance_limit", "evidence_only"] | None = None
    requirements: list[EvidenceRequirementInput] = Field(default_factory=list)
    references: list[EvidenceReference] = Field(default_factory=list)
    conditions: list[ExtractedCondition] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_reference_ids(self) -> EvidenceReviewInput:
        ids = [item.reference_id for item in self.references]
        if len(ids) != len(set(ids)):
            raise ValueError("Evidence reference_id가 중복되었습니다.")
        known = set(ids)
        for condition in self.conditions:
            unknown = set(condition.evidence_reference_ids) - known
            if unknown:
                raise ValueError(f"조건 {condition.condition_id}가 없는 Evidence를 참조합니다: {sorted(unknown)}")
        for requirement in self.requirements:
            unknown = set(requirement.evidence_reference_ids) - known
            if unknown:
                raise ValueError(f"Requirement {requirement.key}가 없는 Evidence를 참조합니다: {sorted(unknown)}")
            if requirement.satisfied and (not requirement.evidence_reference_ids or requirement.missing_item is not None):
                raise ValueError(f"충족 Requirement {requirement.key}에는 근거 ID가 필요합니다.")
            if not requirement.satisfied and not (requirement.missing_item or "").strip():
                raise ValueError(f"미충족 Requirement {requirement.key}에는 missing_item이 필요합니다.")
        if self.status == "Sufficient" and not self.references:
            raise ValueError("Evidence가 Sufficient인데 근거 문서 reference가 없습니다.")
        if self.status == "Sufficient" and any(not item.satisfied for item in self.requirements):
            raise ValueError("Evidence가 Sufficient인데 미충족 Requirement가 있습니다.")
        if self.status == "Sufficient" and self.review_type is not None and not self.requirements and self.review_type != "evidence_only":
            raise ValueError("Evidence가 Sufficient인데 review_type별 필수 Requirement 목록이 없습니다.")
        if self.status != "Sufficient" and not (self.missing_items or self.notes):
            raise ValueError("Evidence가 충분하지 않으면 누락자료 또는 판단 사유를 적어야 합니다.")
        return self


CalculationOperation = Literal[
    "sum_transactions",
    "multiply",
    "percentage_of",
    "threshold_percentage",
    "divide", "subtract", "source_value", "add", "allocate",
    "present_value", "effective_interest", "lower_of_cost_nrv", "expected_value", "recoverable_shortfall",
]


class CalculationResultInput(BaseModel):
    """A Stage 4 Code result plus enough provenance for Agent04 to re-check it."""

    calculation_id: str
    name: str
    status: Literal["Completed", "Skipped", "Failed"]
    operation: CalculationOperation | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    formula: str | None = None
    result: int | float | None = None
    result_unit: str | None = "KRW"
    source_transaction_ids: list[str] = Field(default_factory=list)
    source_file_ids: list[str] = Field(default_factory=list)
    evidence_reference_ids: list[str] = Field(default_factory=list)
    explanation: str | None = None
    finding_id: str | None = None
    journal_entry: dict[str, str] | None = None
    input_calculation_ids: dict[str, str] = Field(default_factory=dict)


class CalculationBundle(BaseModel):
    status: Literal["Completed", "Skipped", "Failed"]
    required: bool = False
    results: list[CalculationResultInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_calculation_ids(self) -> CalculationBundle:
        ids = [item.calculation_id for item in self.results]
        if len(ids) != len(set(ids)):
            raise ValueError("calculation_id가 중복되었습니다.")
        if self.status == "Completed" and self.required and not self.results:
            raise ValueError("계산이 필요한데 Completed 결과가 비어 있습니다.")
        return self


class ReviewPackage(BaseModel):
    """Versioned input contract from Stages 2, 3 and 4 to Agents 03 and 04."""

    handoff_version: Literal["agent34.v1", "agent34.v2"] = "agent34.v2"
    run_id: str | None = None
    case_version: int = Field(default=1, ge=1)
    closing_date: date = date(2026, 12, 31)
    case: CaseInput
    evidence_review: EvidenceReviewInput
    calculation: CalculationBundle


class BasisReference(BaseModel):
    reference_id: str
    reference_type: Literal["Evidence", "Calculation"]
    supports: str


class FindingAssessment(BaseModel):
    """Agent03's traceable disposition for one Stage 2 screening signal."""

    finding_id: str
    disposition: Literal["Resolved", "Unresolved", "NotApplicable"]
    rationale: str
    evidence_reference_ids: list[str] = Field(default_factory=list)
    calculation_ids: list[str] = Field(default_factory=list)


class AccountingReviewDraft(BaseModel):
    """Agent03 output consumed by Agent04 and displayed to the accountant."""

    case_id: str
    risk: Literal["High", "Low", "Not Assessed"]
    evidence: Literal["Sufficient", "Insufficient"]
    status: WorkStatus
    issue: str
    opinion: str
    action: str
    # RAG 사례 검색용 쟁점 한 문장: 회사·금액·날짜·결론 없이 '~인지'로 일반화 (graph/rag.py)
    search_issue: str = ""
    basis_references: list[BasisReference] = Field(default_factory=list)
    finding_assessments: list[FindingAssessment] = Field(default_factory=list)
    remaining_accounting_questions: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    accountant_decision_required: bool = True
    policy_adjustments: list[str] = Field(default_factory=list)


class ControlCheck(BaseModel):
    code: str
    label: str
    passed: bool | None
    message: str
    references: list[str] = Field(default_factory=list)


class ControlAgentFindings(BaseModel):
    """Agent04's semantic checks; exact source/math checks are performed in Python."""

    opinion_supported: bool
    unsupported_claims: list[str] = Field(default_factory=list)
    opinion_review: str
    accounting_reasoning_supported: bool
    accounting_reasoning_review: str
    finding_resolution_supported: bool
    finding_resolution_review: str
    disposition_supported: bool
    disposition_review: str
    normal_treatment_supported: bool | None
    normal_treatment_review: str
    reviewed_reference_ids: list[str] = Field(default_factory=list)
    accountant_handoff_summary: str
    # RAG(회계기준·공개 사례 검색) 근거 검수. 검색 결과가 없으면 기본값 그대로 둔다.
    standards_conflict: bool = False  # 의견 결론이 '직접' 조항과 분명히 어긋날 때만 true
    standards_review: str = ""
    standards_feedback: list[str] = Field(default_factory=list)  # 3번이 보완할 기준 근거 ("K-IFRS 제○호 문단 ○: …")


class ControlReferenceRepair(BaseModel):
    """One bounded retry may repair only Agent04's reviewed reference ID list."""

    reviewed_reference_ids: list[str] = Field(default_factory=list)


class ControlReviewResult(BaseModel):
    case_id: str
    disposition: Literal["Pass", "Rework"]
    checks: list[ControlCheck]
    rework_requests: list[str] = Field(default_factory=list)
    standards_feedback: list[str] = Field(default_factory=list)  # RAG 근거로 3번에 주는 보완 피드백 (Rework 아님)
    accountant_handoff_summary: str
    accountant_approval_required: bool = True


class AgentReviewResponse(BaseModel):
    run_id: str | None = None
    case_id: str
    case_version: int
    case: CaseInput
    accounting_review: AccountingReviewDraft
    control_review: ControlReviewResult
    human_decision: Literal["Awaiting", "NotRequired", "Approved", "Rejected"]
    processing_state: Literal["WaitingHuman", "Completed", "Rework"]
    allowed_actions: list[Literal["Approve", "Reject", "AddEvidence", "CreateRequest"]]
    human_review: dict[str, Any] | None = None
