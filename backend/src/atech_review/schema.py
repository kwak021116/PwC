"""To-Be 1·2 단계에서 주고받는 데이터 구조.

모든 거래는 txn_id(전표번호)와 source(파일·시트·행)를 끝까지 유지한다.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

Ledger = Literal["AR", "AP"]  # AR=매출원장, AP=비용원장

Perspective = Literal["연말 고액매출", "반복적인 유사비용", "주요 고객 거래", "신규 해외거래"]

PERSPECTIVE_CODES: dict[str, str] = {
    "연말 고액매출": "YE_SALE",
    "반복적인 유사비용": "REPEAT_EXP",
    "주요 고객 거래": "MAJOR_CUST",
    "신규 해외거래": "NEW_FOREIGN",
}


# ── To-Be 1: 자료 정규화 ───────────────────────────────────────────────
class SourceRef(BaseModel):
    file: str
    sheet: str
    row: int  # Excel 행 번호 (1부터)


class Transaction(BaseModel):
    txn_id: str
    ledger: Ledger
    date: date
    counterparty_code: str
    counterparty_name: str
    amount: int  # 공급가액 (원)
    memo: str | None = None
    quantity: int | None = None
    unit_price: int | None = None
    # 매출원장 전용
    country: str | None = None
    is_foreign: bool | None = None
    item_code: str | None = None
    item_name: str | None = None
    ship_date: date | None = None
    # 비용원장 전용
    account_code: str | None = None
    account_name: str | None = None
    posting_class: str | None = None  # 전기 분류 (비용/자산/부채). 없으면 손익 비용으로 본다
    source: SourceRef


class FinancialSummary(BaseModel):
    title: str
    years: list[str]
    items: dict[str, dict[str, float]]  # 항목 -> {연도: 값}
    monthly_sales: dict[str, dict[str, float]]  # 월 -> {연도: 값}
    memo: str | None = None
    source_file: str


class ReconciliationCheck(BaseModel):
    name: str
    expected: float
    actual: float
    difference: float
    passed: bool
    note: str | None = None


class ColumnMapping(BaseModel):
    """원장 열 매핑 결과. method는 매핑을 정한 주체 (사전/AI)."""

    file: str
    ledger: Ledger
    header_row: int
    mapping: dict[str, str]  # 스키마 필드 -> 원본 열 이름
    method: Literal["dictionary", "ai"]
    unmapped_headers: list[str] = Field(default_factory=list)


class NormalizedData(BaseModel):
    sales: list[Transaction]
    expenses: list[Transaction]
    financials: FinancialSummary
    reconciliation: list[ReconciliationCheck]
    column_mappings: list[ColumnMapping] = Field(default_factory=list)


# ── To-Be 1: Code 집계 (Tool이 사용) ──────────────────────────────────
class CounterpartyProfile(BaseModel):
    counterparty_code: str
    counterparty_name: str
    ledger: Ledger
    txn_count: int
    total_amount: int
    first_date: date
    last_date: date
    active_months: list[int]
    is_foreign: bool | None = None
    country: str | None = None
    amount_rank: int  # 같은 원장 내 연간 금액 순위 (1=최대)
    count_rank: int  # 같은 원장 내 거래 건수 순위 (1=최다)
    share_of_ledger: float  # 같은 원장 합계 대비 비중


class ScreeningContext(BaseModel):
    closing_date: date
    profiles: list[CounterpartyProfile]


class ToolCall(BaseModel):
    """Agent의 Tool 호출 기록 (추적·검증용)."""

    stage: str  # 예: triage:연말 고액매출:1
    tool: str
    args: dict[str, Any]
    returned_txn_ids: list[str] = Field(default_factory=list)


# ── 사실 유형 (Agent가 인용, Code가 검산) ─────────────────────────────
# Code가 원장에서 같은 값을 다시 계산해 검산한다. 어떤 사실이 중요한지, 선정할지는 정하지 않는다.
CLAIM_TYPES: dict[str, str] = {
    "days_to_closing": "전표(txn_id)의 거래일부터 결산일까지 일수 (정수)",
    "ship_lag_days": "전표(txn_id)의 거래일→출고일 일수 (정수, 출고일 있는 매출만)",
    "amount": "전표(txn_id)의 금액 (원)",
    "amount_ratio_to_others": "전표(txn_id) 금액 ÷ 같은 거래처 다른 거래들의 평균 금액",
    "field_value": "전표(txn_id)의 필드(field) 값 — 비고·적요는 원문 일부를 그대로 인용",
    "txn_count": "거래처(counterparty_code)의 연간 거래 건수",
    "active_months": "거래처(counterparty_code)가 거래한 달 수",
    "first_date": "거래처(counterparty_code)의 첫 거래일 (YYYY-MM-DD)",
    "share_of_ledger": "거래처(counterparty_code) 연간 금액 ÷ 원장 합계",
    "unit_price_cv": "거래처(counterparty_code) 거래들의 단가 변동계수 (item을 주면 그 품목만)",
    "amount_cv": "전표 목록(txn_ids) 금액의 변동계수",
    "same_field_count": "같은 거래처 다른 거래 중 필드(field) 값이 전표(txn_id)와 같은 건수 (정수)",
}


class Claim(BaseModel):
    type: str = Field(description="사실 유형 (CLAIM_TYPES 중 하나)")
    txn_id: str | None = Field(default=None, description="전표 대상 유형이면 전표번호")
    txn_ids: list[str] = Field(default_factory=list, description="amount_cv면 전표번호 목록")
    counterparty_code: str | None = Field(default=None, description="거래처 대상 유형이면 거래처 코드")
    field: str | None = Field(default=None, description="field_value면 필드 이름 (예: memo, ship_date, item_name)")
    item: str | None = Field(default=None, description="unit_price_cv를 한 품목으로 한정할 때 품목명")
    value: str = Field(description="표나 Tool 결과에 표시된 값 그대로 (숫자도 문자열로, 예: \"250\", \"1.23\")")


# ── To-Be 2-1: 분석적 절차 모집단 (Code) ─────────────────────────────
class Finding(BaseModel):
    """분석 절차 하나가 이 관점 × 거래처에서 찾은 내용 (Code 계산)."""

    technique: str  # 예: T2 기간 집중도
    description: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    docs: list[str] = Field(default_factory=list)  # 이 절차의 결과를 확인하는 표준 자료 (감사 실무)


class PopulationItem(BaseModel):
    """Screening 모집단의 한 단위 = 관점 × 거래처. 분석 절차에 걸린 전표와 근거를 담는다."""

    perspective: Perspective
    ledger: Ledger
    counterparty_code: str
    counterparty_name: str
    txn_ids: list[str]
    findings: list[Finding]


class Population(BaseModel):
    items: list[PopulationItem]
    diagnostics: dict[str, Any] = Field(default_factory=dict)  # 절차별 원장 단위 진단값 (벤포드 등)


class ScopeRow(BaseModel):
    """판정 표의 한 행 = 모집단 단위(관점 × 거래처) 1개."""

    row_id: str
    perspective: Perspective
    ledger: Ledger
    counterparty_code: str
    counterparty_name: str
    txn_ids: list[str]  # 분석 절차에 걸린 전표
    findings: list[Finding] = Field(default_factory=list)  # 이 행이 모집단에 들어온 근거
    facts: dict[str, str] = Field(default_factory=dict)  # 사실 점검(Code)에 해당한 항목 → 근거 사실
    text: str  # AI에게 보여주는 행 (Code 집계 결과)


# ── To-Be 2-2: 가지치기 ──────────────────────────────────────────────
class RowDecision(BaseModel):
    """AI 가지치기 판정 1행. 사실을 먼저 쓰고 그 사실로 정상 여부를 정한다 (필드 순서대로 작성)."""

    row_id: str = Field(description="표의 row_id 그대로")
    fact: str = Field(description="판단 근거: 이 행의 값을 인용한 사실 1문장 (먼저 쓴다)")
    normal: bool = Field(description="걸린 거래가 이 거래처의 평소 거래로 설명되면 true. 확신이 없으면 false")
    claims: list[Claim] = Field(default_factory=list, description="normal=true면 근거 사실 1~2개 (Code가 검산)")


class TriageDraft(BaseModel):
    decisions: list[RowDecision] = Field(description="표의 모든 행에 하나씩")


class RowRecord(BaseModel):
    row: ScopeRow
    decided_by: Literal["Code", "AI"]  # Code = 원장으로 설명할 수 없는 사실로 확정, AI = 가지치기 대상
    decision: RowDecision | None = None  # AI 판정 (Code 확정이면 None, AI 판정이 끝내 검산 실패여도 None)
    errors: list[str] = Field(default_factory=list)


# ── 최종 결과 (3단계 Evidence Review로 넘기는 형식) ──────────────────
class CaseTransaction(BaseModel):
    """Case에 묶인 전표 1건. 3단계가 원장을 다시 조회하지 않아도 되도록 주요 필드를 담는다."""

    txn_id: str
    date: date
    amount: int
    counterparty_name: str
    item_name: str | None = None
    account_name: str | None = None
    ship_date: date | None = None
    memo: str | None = None
    source: SourceRef  # 원장 파일·시트·행


Cycle = Literal["revenue_collection", "acquisition_payment"]


class Reason(BaseModel):
    """거래순환 Screening의 선정 사유 코드 1개와 그 근거 사실 (Code 계산 또는 검증된 원문 인용)."""

    code: str  # 예: RC-1, PO-2 (config/cycle_screening.yaml의 reasons)
    assertion: str  # 예: cutoff, occurrence
    effect: Literal["include", "llm", "raise", "diagnostic"]
    fact: str
    txn_ids: list[str] = Field(default_factory=list)
    source: Literal["code", "llm"] = "code"


class Case(BaseModel):
    """검토 후보 Case = 거래처·전표 집합. 동일 전표 중복 후보는 관점 근거를 합쳐 표현한다."""

    case_id: str  # SCR-<관점코드>-<거래처코드>
    perspective: Perspective
    findings: list[Finding]  # 이 Case가 모집단에 들어온 분석 절차 근거 (Code)
    ledger: Ledger
    counterparty_code: str
    counterparty_name: str
    txn_ids: list[str]
    transactions: list[CaseTransaction]
    total_amount: int  # Code가 원장에서 재합산
    period_from: date
    period_to: date
    decided_by: Literal["Code", "AI"]  # Code = 원장으로 설명할 수 없는 사실로 확정, AI = 가지치기에서 남김
    facts: dict[str, str] = Field(default_factory=dict)  # 사실 점검(Code)에 해당한 항목 → 근거 사실
    selection_reason: str
    docs_to_check: list[str]  # 분석 절차별 표준 확인 자료
    review_priority: Literal["High", "Medium", "Low"]
    judgment_failed: bool = False  # AI 판정이 검산을 끝내 통과하지 못해 가지치기하지 않고 남김
    failure_reasons: list[str] = Field(default_factory=list)
    # 거래순환 Screening이 채우는 필드 (기존 Screening 결과에는 없음)
    cycle: Cycle | None = None
    assertions: list[str] = Field(default_factory=list)
    reasons: list[Reason] = Field(default_factory=list)
    hypothesis: str | None = None
    # 검토 깊이: full = 정밀 검토(증빙·계산·회계의견 전체), check = 확인 목록(가설 하나만 증빙으로 확인, 걸리면 full로)
    review_depth: Literal["full", "check"] | None = None
    depth_reason: str | None = None


class NotSelected(BaseModel):
    """모집단에 들어왔지만 AI가 '확실히 정상'으로 가지치기한 관점 × 거래처 (검산을 통과한 근거를 남긴다)."""

    perspective: Perspective
    ledger: Ledger
    counterparty_code: str
    counterparty_name: str
    txn_ids: list[str]
    findings: list[Finding] = Field(default_factory=list)
    facts: dict[str, str] = Field(default_factory=dict)  # 사실 점검(Code)에 해당한 항목 (가지치기 가능 항목만)
    reason: str  # AI가 정상으로 본 근거
    claims: list[Claim] = Field(default_factory=list)  # Code 검산을 통과한 근거 사실
    reasons: list[Reason] = Field(default_factory=list)  # 거래순환 Screening: 걸렸던 사유 코드
    excluded_by: Literal["AI", "Code"] = "AI"  # Code = 명백히 사소한 금액


class ProcedureItem(BaseModel):
    """범위 절차 목록의 전표 1건. 증빙과 일괄 대조할 수 있도록 원장 주요 필드를 담는다."""

    txn_id: str
    ledger: Ledger
    counterparty_code: str
    counterparty_name: str
    date: date
    amount: int
    ship_date: date | None = None
    item_name: str | None = None
    account_name: str | None = None
    memo: str | None = None
    source: SourceRef
    reason_codes: list[str]  # 이 전표를 목록에 넣은 범위 사유 (예: RC-1, XK-1)
    facts: list[str] = Field(default_factory=list)
    case_id: str | None = None  # 같은 전표가 이상 Case에도 있으면 그 Case (이미 정밀 검토 대상)


class ProcedureList(BaseModel):
    """범위 절차 1개의 대상 목록 (거래순환 Screening).

    이상 여부와 무관하게 조건만 맞으면 걸리는 범위 사유(Cut-off·계약조건·개별 중요 항목·표본)의 대상이다.
    거래처마다 따로 조사하는 Case가 아니라, 하나의 절차로 목록 전체를 증빙과 대조한다 (감사 실무의 Cut-off 테스트 등).
    """

    procedure_id: str  # <순환>.<주장> (예: revenue_collection.cutoff)
    cycle: Cycle
    assertion: str
    name: str
    reason_codes: list[str]
    hypothesis: str | None = None
    docs_to_check: list[str] = Field(default_factory=list)
    items: list[ProcedureItem]
    total_amount: int
    counterparties: int


class ScreeningResult(BaseModel):
    closing_date: date
    diagnostics: dict[str, Any] = Field(default_factory=dict)  # 분석 절차별 원장 단위 진단값
    cases: list[Case]  # 우선순위 → 금액 순
    not_selected: list[NotSelected]
    stats: dict[str, int]
    # 거래순환 Screening: 범위 절차 대상 목록 (Case와 별도로 일괄 대조). 기존 Screening 결과에는 없음
    procedure_lists: list[ProcedureList] = Field(default_factory=list)
