"""거래순환 Screening 그래프가 주고받는 데이터 구조와 LangGraph State."""

from __future__ import annotations

import operator
from datetime import date
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

from ..schema import Claim, Cycle, NormalizedData, Reason, ScreeningResult


class Materiality(BaseModel):
    basis: Literal["operating_income", "revenue"]
    basis_item: str
    basis_amount: float
    overall: int
    performance: int
    trivial: int
    performance_ratio: float | None = None  # 수행중요성 / 전체 중요성 (위험평가로 정함)
    performance_note: str | None = None  # 그 비율을 고른 이유


class RiskAssessment(BaseModel):
    """순환 수준 위험평가 결과 (Code)."""

    materiality: Materiality
    indicators: dict[str, Any] = Field(default_factory=dict)
    elevated: list[str] = Field(default_factory=list)  # "revenue_collection.cutoff" 형식
    notes: list[str] = Field(default_factory=list)


class Signal(BaseModel):
    """분석 절차 하나가 전표에 붙인 사유 (사유 코드 1개 × 거래처 1곳)."""

    code: str
    cycle: Cycle
    assertion: str
    effect: Literal["include", "llm", "raise", "diagnostic"]
    priority: Literal["High", "Medium", "Low"] = "Low"
    ledger: Literal["AR", "AP"]
    counterparty_code: str
    txn_ids: list[str]
    fact: str
    source: Literal["code", "llm"] = "code"

    def reason(self) -> Reason:
        return Reason(code=self.code, assertion=self.assertion, effect=self.effect, fact=self.fact,
                      txn_ids=self.txn_ids, source=self.source)


class Unit(BaseModel):
    """판정 단위 = 순환 × 거래처 × 주장."""

    unit_id: str
    cycle: Cycle
    assertion: str
    ledger: Literal["AR", "AP"]
    counterparty_code: str
    counterparty_name: str
    txn_ids: list[str]
    amount: int
    signals: list[Signal]


class UnitDecision(BaseModel):
    """route 또는 LLM 판정 결과 1건."""

    unit_id: str
    outcome: Literal["include", "exclude", "diagnostic", "llm"]
    decided_by: Literal["Code", "AI"]
    priority: Literal["High", "Medium", "Low"] = "Low"
    reason: str
    claims: list[Claim] = Field(default_factory=list)
    judgment_failed: bool = False
    errors: list[str] = Field(default_factory=list)


class JudgeBatch(BaseModel):
    batch_id: str
    group: str  # "<cycle>.<assertion>"
    unit_ids: list[str]
    attempt: int = 1
    feedback: dict[str, list[str]] = Field(default_factory=dict)


class LLMCall(BaseModel):
    node: str
    model: str
    effort: str
    service_tier: str | None = None
    input_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    seconds: float = 0.0
    succeeded: bool = True
    error: str | None = None


class JudgeOutcome(BaseModel):
    batch: JudgeBatch
    accepted: dict[str, UnitDecision] = Field(default_factory=dict)  # 검산을 통과한 판정
    failed: dict[str, list[str]] = Field(default_factory=dict)  # unit_id -> 검산 실패 사유


class ScreeningState(TypedDict, total=False):
    # 입력
    data: NormalizedData
    closing_date: date
    # assess_risk
    risk: RiskAssessment
    index: Any  # LedgerIndex (체크포인터 없이 실행하므로 직렬화하지 않는다)
    # procedures · text_signals (병렬 노드가 누적)
    signals: Annotated[list[Signal], operator.add]
    diagnostics: Annotated[list[dict[str, Any]], operator.add]
    # route
    units: dict[str, Unit]
    route_decisions: dict[str, UnitDecision]
    batches: list[JudgeBatch]
    # judge (병렬 배치가 누적)
    judge_outcomes: Annotated[list[JudgeOutcome], operator.add]
    llm_calls: Annotated[list[LLMCall], operator.add]
    # finalize
    result: ScreeningResult
    trace: dict[str, Any]
