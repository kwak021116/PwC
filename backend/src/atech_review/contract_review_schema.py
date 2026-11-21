"""2번 계약·증빙 검토의 출력 구조.

검토 기준은 쟁점 유형이 아니라 감사의 경영자 주장(assertion)이다. 어떤 계약이든 같은 질문을 한다.
- 에이전트: 계약서·회계정책의 조건(ContractTerm)과 증빙의 이행 사건(EvidenceEvent)을 공통 형식으로 옮긴다.
- Code: 원문에 있는 값만 남기고, 숫자 비교로 끝나는 주장(발생·정확성·기간귀속·완전성)을 판정한다.
- 에이전트: 권리·의무처럼 성격 판단이 필요한 것만 판정하고, Code가 인용을 검증한다.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Assertion = Literal["occurrence", "accuracy", "cutoff", "completeness", "classification", "valuation"]
ASSERTION_LABELS: dict[str, str] = {
    "occurrence": "발생",
    "accuracy": "정확성",
    "cutoff": "기간귀속",
    "completeness": "완전성",
    "classification": "성격·분류",
    "valuation": "평가",
}
FindingStatus = Literal["ok", "issue", "insufficient", "judgment"]
STATUS_LABELS: dict[str, str] = {"ok": "적정", "issue": "오류 의심", "insufficient": "자료 부족",
                                 "judgment": "판단 필요"}

# 인식(또는 비용 확정) 시점을 정하는 사건. 증빙의 이행 사건도 같은 이름을 쓴다.
Trigger = Literal["order", "shipment", "delivery", "acceptance", "completion", "service_period", "progress", "other"]
TRIGGER_LABELS: dict[str, str] = {
    "order": "주문·발주", "shipment": "출고·선적", "delivery": "인도·도착", "acceptance": "검수 승인",
    "completion": "작업 완료", "service_period": "용역·이용 기간 경과", "progress": "진행 정도", "other": "기타",
}
# 성격·분류 판정의 회계처리 구분. 에이전트는 기대 처리와 원장 처리를 이 이름으로 답하고, 비교는 Code가 한다
Treatment = Literal["revenue", "expense", "asset", "liability", "revenue_deduction"]
TREATMENT_LABELS: dict[str, str] = {"revenue": "매출", "expense": "비용", "asset": "자산", "liability": "부채",
                                    "revenue_deduction": "매출 차감"}
# 계산 노드에 넘기는 값의 이름. 이 밖의 이름은 values에 두지 않는다.
VALUE_KEYS: dict[str, str] = {
    "recorded_date": "원장 기록일", "closing_date": "결산일", "amount": "원장 금액(공급가액)",
    "condition_date": "인식 조건 충족일", "period_from": "대가의 기간 시작", "period_to": "대가의 기간 끝",
    "progress_rate": "결산일 기준 진행률", "contract_amount": "계약 총액", "recorded_to_date": "결산일까지 기록한 금액",
    "ledger_amount": "원장 금액", "evidence_amount": "증빙 금액", "ledger_unit_price": "원장 단가",
    "contract_unit_price": "계약 단가", "quantity": "수량",
    "total_amount": "기간 거래 합계", "transactions": "거래 수", "limit": "한도", "excess": "한도 초과액",
    "threshold": "장려금 기준금액", "rate": "율", "base": "장려금 기준 (total|excess)", "obligation": "장려금 의무액",
    "expected_treatment": "기대 처리", "recorded_treatment": "원장 처리", "split_required": "수행의무별 분리 필요",
    "adjustment_required": "충당·감액 필요", "estimated_amount": "충당·감액 추정 기준 금액",
    "expected_recovery": "회수 예상액", "receivable_amount": "판정 거래의 채권 금액(원장 합계)",
    "after_from": "결산일 후 몫의 시작", "after_to": "결산일 후 몫의 끝",
    "period_price": "기간 단가 (월·일 대가)", "period_unit": "기간 단가의 단위 (month|day)",
    "unrecorded_amount": "원장에 없는 이행 금액 (증빙 원문)",
}
# 오류 의심 판정에 붙이는 계산 종류. 계산 노드는 이것으로 식을 고른다
Calc = Literal["full", "prorate", "progress_excess", "limit_excess", "incentive", "amount_diff", "unit_price_diff",
               "reclassify", "allocate", "allowance", "unrecorded",
               "tool"]  # tool: 묶음 판단 모드에서 에이전트가 계산 툴로 구한 금액
TermCategory = Literal["recognition", "consideration", "period", "right_obligation", "other"]
ConsiderationKind = Literal["unit_price", "limit", "volume_incentive", "discount", "return", "other"]
RightKind = Literal["consignment", "repurchase", "lease", "deposit", "warranty", "multiple_obligations",
                    "capital_improvement", "other"]


class Quote(BaseModel):
    """원문 인용. Code가 문서의 그 페이지에 실제로 있는지 확인한 것만 남는다."""

    file_name: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1)


class ContractTerm(BaseModel):
    """계약서·회계정책의 조건 한 개."""

    term_id: str = Field(min_length=1)  # Code가 붙인다: "<파일명>#<번호>"
    category: TermCategory
    summary: str = Field(min_length=1)
    trigger: Trigger | None = None  # recognition: 무엇이 일어나면 인식하는가
    consideration: ConsiderationKind | None = None
    right: RightKind | None = None
    amount: int | None = None  # 한도·기준금액·단가
    rate: float | None = None  # 율 (3% → 0.03)
    base: Literal["total", "excess"] | None = None  # 장려금 등: 전체 금액 기준 / 기준 초과분 기준
    period_from: dt.date | None = None
    period_to: dt.date | None = None
    quote: Quote


class EvidenceEvent(BaseModel):
    """증빙에 적힌 이행 사건 한 개 (언제 무엇이 일어났나)."""

    event: Trigger
    date: dt.date
    amount: int | None = None
    quantity: int | None = None
    description: str | None = None  # 무엇을 했나 (품목·작업 내용·구역 등)
    period_from: dt.date | None = None  # 용역·이용 기간이 적혀 있으면 그 기간
    period_to: dt.date | None = None
    progress_rate: float | None = None  # 진행 보고의 진행률 (0~1)
    quote: Quote


class DocumentReading(BaseModel):
    """문서 1건을 2번 관점에서 읽은 결과 (조건 + 사건). 원문에 없는 값은 Code가 버린다."""

    file_name: str = Field(min_length=1)
    terms: list[ContractTerm] = Field(default_factory=list)
    events: list[EvidenceEvent] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    agent_error: str | None = None


class Finding(BaseModel):
    """주장 하나에 대한 판정."""

    assertion: Assertion
    status: FindingStatus
    txn_ids: list[str] = Field(min_length=1)
    summary: str = Field(min_length=1)
    decided_by: Literal["code", "agent"]
    term_ids: list[str] = Field(default_factory=list)
    evidence: list[Quote] = Field(default_factory=list)  # 원문 대조를 통과한 인용
    documents: list[str] = Field(default_factory=list)  # 근거 문서 파일명
    values: dict[str, bool | int | float | str] = Field(default_factory=dict)  # 계산 노드에 넘길 값
    calc: Calc | None = None  # 오류 의심일 때 계산 노드가 쓸 식
    sources: dict[str, str] = Field(default_factory=dict)  # 값 이름 → 그 값을 가져온 조건 번호 또는 증빙 파일명
    price_term_ids: list[str] = Field(default_factory=list)  # 수행의무 배분: 의무별 가격이 적힌 조건
    missing_item: str | None = None  # 자료 부족일 때 무엇이 필요한가
    judgment_point: str | None = None  # 판단 필요일 때 결론이 갈리는 지점 (사실은 있고 해석이 갈림)

    @model_validator(mode="after")
    def validate_status(self) -> Finding:
        if self.status == "insufficient" and not (self.missing_item or "").strip():
            raise ValueError("자료 부족에는 필요한 자료(missing_item)가 있어야 합니다.")
        if self.status != "insufficient" and self.missing_item:
            raise ValueError("missing_item은 자료 부족에만 둡니다.")
        if (self.status == "judgment") != bool((self.judgment_point or "").strip()):
            raise ValueError("judgment_point는 판단 필요에만, 판단 필요에는 반드시 둡니다.")
        if unknown := set(self.values) - set(VALUE_KEYS):
            raise ValueError(f"values에 정해지지 않은 이름이 있습니다: {sorted(unknown)}")
        if (self.status == "issue") != (self.calc is not None):
            raise ValueError("계산 종류(calc)는 오류 의심에만, 오류 의심에는 반드시 둡니다.")
        if unknown := set(self.sources) - set(self.values):
            raise ValueError(f"sources에 values에 없는 이름이 있습니다: {sorted(unknown)}")
        if not set(self.price_term_ids) <= set(self.term_ids):
            raise ValueError("price_term_ids는 term_ids 안에 있어야 합니다.")
        return self


class BundleReview(BaseModel):
    """검토 단위 하나 (계약 묶음, 또는 계약서 없이 증빙만 있는 거래처) 의 결과."""

    review_id: str = Field(min_length=1)
    contract_no: str | None = None
    counterparty_names: list[str] = Field(min_length=1)
    txn_ids: list[str] = Field(min_length=1)
    documents: list[str] = Field(default_factory=list)
    terms: list[ContractTerm] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    needs_human: str | None = None  # 에이전트 판단이 검증을 통과하지 못하는 등 사람이 봐야 하는 이유
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_findings(self) -> BundleReview:
        inside = set(self.txn_ids)
        for f in self.findings:
            if not set(f.txn_ids) <= inside:
                raise ValueError(f"{self.review_id}: 다른 검토 단위의 거래가 판정에 들어갔습니다.")
        return self


class DataRequest(BaseModel):
    txn_ids: list[str] = Field(min_length=1)
    item: str = Field(min_length=1)
    reason: str = Field(min_length=1)


# ── 계산 (오류 의심의 수정 금액, 코드) ─────────────────────────────────
CalcStatus = Literal["done", "pending", "review"]
CALC_STATUS_LABELS: dict[str, str] = {"done": "계산됨", "pending": "계산 보류(자료요청)",
                                      "review": "금액 미확정(회계사 확인)"}  # 금액식이 검증을 통과하지 못함
# 4번(통제 검수)이 다시 계산할 수 있는 연산. changhoon_review.models.CalculationOperation과 같아야 한다
Operation = Literal["sum_transactions", "multiply", "percentage_of", "threshold_percentage"]


class CalcInput(BaseModel):
    """계산에 쓴 값 하나와 그 출처 (원장 거래, 조건 번호, 증빙 파일)."""

    name: str
    value: int | float | str
    source: str


class Step(BaseModel):
    """계산 한 단계를 4번이 같은 연산으로 다시 계산할 수 있게 적은 것."""

    name: str
    operation: Operation
    inputs: dict[str, Any] = Field(default_factory=dict)
    result: int
    txn_ids: list[str] = Field(default_factory=list)
    term_ids: list[str] = Field(default_factory=list)
    final: bool = False  # 이 단계의 결과가 곧 수정 금액


class Adjustment(BaseModel):
    """오류 의심 판정 하나의 수정 금액."""

    calc_id: str = Field(min_length=1)
    review_id: str
    assertion: Assertion
    calc: Calc
    txn_ids: list[str] = Field(min_length=1)
    status: CalcStatus
    formula: str = ""
    inputs: list[CalcInput] = Field(default_factory=list)
    amount: int | None = None
    upper_bound: bool = False  # 거래 금액 전체를 옮기지만 실제 수정액은 후속 측정에 따라 다름 (재분류)
    breakdown: dict[str, int] = Field(default_factory=dict)  # 의무별 배분 등
    steps: list[Step] = Field(default_factory=list)
    effect: str = ""  # 회계 영향 한 줄
    missing_item: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Adjustment:
        if self.status == "pending" and not (self.missing_item or "").strip():
            raise ValueError("계산 보류에는 필요한 자료(missing_item)가 있어야 합니다.")
        if self.status == "done" and self.amount is None:
            raise ValueError("계산됨에는 금액이 있어야 합니다.")
        return self


class ContractReviewResult(BaseModel):
    """2번 노드의 최종 출력."""

    reviews: list[BundleReview]
    common_terms: list[ContractTerm] = Field(default_factory=list)  # 회계정책 등 모든 거래에 적용
    data_requests: list[DataRequest] = Field(default_factory=list)
    adjustments: list[Adjustment] = Field(default_factory=list)  # 오류 의심마다 수정 금액

    @property
    def findings(self) -> list[Finding]:
        return [f for r in self.reviews for f in r.findings]

    @property
    def stats(self) -> dict[str, dict[str, int]]:
        counts = Counter((f.assertion, f.status) for f in self.findings)
        return {ASSERTION_LABELS[a]: {STATUS_LABELS[s]: counts.get((a, s), 0) for s in STATUS_LABELS}
                for a in ASSERTION_LABELS}

    @property
    def conflicts(self) -> list[dict[str, object]]:
        """여러 계약 묶음에 든 거래(1번이 허용)에서 같은 주장의 판정이 묶음마다 다른 것. 사람 검토로 간다."""
        seen: dict[tuple[str, str], dict[str, set[str]]] = {}
        for r in self.reviews:
            for f in r.findings:
                for t in f.txn_ids:
                    seen.setdefault((t, f.assertion), {}).setdefault(r.review_id, set()).add(f.status)
        out = []
        for (t, a), by_review in seen.items():
            if len(by_review) > 1 and len({frozenset(v) for v in by_review.values()}) > 1:
                out.append({"txn_id": t, "assertion": ASSERTION_LABELS[a],
                            "statuses": {r: sorted(STATUS_LABELS[x] for x in v) for r, v in by_review.items()}})
        return out
