"""To-Be 4 집계·조건 비교·금액 산출 결과 구조."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .evidence_schema import ParameterValue, ReviewType


class CalculationInput(BaseModel):
    name: str = Field(min_length=1)
    value: ParameterValue
    unit: str = Field(min_length=1)
    source_fact_name: str = Field(min_length=1)
    document_id: str = Field(min_length=1)


class CalculationResult(BaseModel):
    case_id: str
    counterparty_code: str
    counterparty_name: str
    review_type: ReviewType | None = None
    processing_status: Literal["Completed", "Skipped", "Failed"]
    method: str | None = None
    inputs: list[CalculationInput] = Field(default_factory=list)
    formula: str | None = None
    condition_met: bool | None = None
    calculated_amount_krw: int | None = None
    result_label: str | None = None
    source_transaction_ids: list[str] = Field(default_factory=list)
    source_document_ids: list[str] = Field(default_factory=list)
    duplicate_of_case_id: str | None = None
    skip_reason: str | None = None
    failure_reason: str | None = None

    @model_validator(mode="after")
    def validate_state(self) -> CalculationResult:
        calculated = (self.method, self.formula, self.condition_met, self.calculated_amount_krw, self.result_label)
        if self.processing_status == "Completed":
            if self.review_type is None or any(value is None for value in calculated):
                raise ValueError("Completed 결과에는 계산 유형·방법·식·조건·금액·결과명이 필요합니다.")
            if self.skip_reason or self.failure_reason or self.duplicate_of_case_id:
                raise ValueError("Completed 결과에는 Skip/Failed 정보가 있을 수 없습니다.")
        elif self.processing_status == "Skipped":
            if any(value is not None for value in calculated) or self.inputs or self.source_transaction_ids:
                raise ValueError("Skipped 결과에는 계산값이나 계산 입력을 넣을 수 없습니다.")
            if not (self.skip_reason or "").strip() or self.failure_reason:
                raise ValueError("Skipped 결과에는 skip_reason만 필요합니다.")
        elif not (self.failure_reason or "").strip() or self.skip_reason:
            raise ValueError("Failed 결과에는 failure_reason만 필요합니다.")
        return self
