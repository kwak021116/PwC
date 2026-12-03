"""2번 계약·증빙 검토의 출력 구조.

검토 기준은 쟁점 유형이 아니라 감사의 경영자 주장(assertion)이다. 어떤 계약이든 같은 질문을 한다.
- 에이전트: 묶음 원문 전체를 보고 판정(오류 의심·자료 부족·판단 필요)과 근거 인용, 계산 종류·값을 낸다.
- Code: 인용·값의 출처를 원문·원장에서 확인하고, 수정 금액을 계산하고, 검증과 엇갈리면 회계사 확인으로 넘긴다.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Assertion = Literal["occurrence", "accuracy", "cutoff", "completeness", "classification", "valuation", "disclosure"]
ASSERTION_LABELS: dict[str, str] = {
    "occurrence": "발생",
    "accuracy": "정확성",
    "cutoff": "기간귀속",
    "completeness": "완전성",
    "classification": "성격·분류",
    "valuation": "평가",
    "disclosure": "표시·공시",
}
FindingStatus = Literal["ok", "issue", "insufficient", "judgment"]
STATUS_LABELS: dict[str, str] = {"ok": "적정", "issue": "오류 의심", "insufficient": "자료 부족",
                                 "judgment": "판단 필요"}


class Quote(BaseModel):
    """원문 인용. Code가 문서의 그 페이지에 실제로 있는지 확인한 것만 남는다."""

    file_name: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1)


class JournalEntry(BaseModel):
    """하나의 수정 분개. 금액은 연결된 Adjustment가 코드로 계산한다."""

    debit: str = Field(min_length=1)
    credit: str = Field(min_length=1)


class AccountBasis(BaseModel):
    """실제 기장 계정 하나와 그 계정을 확인한 거래·인용."""

    account: str = Field(min_length=1)
    # ledger: 원장 계정 열과 같음 / document: 원문 인용 / ledger_role: 계정 열이 없는 원장의 행 (기장 사실과 금액만 입증,
    # 계정명은 에이전트가 제시한 미확인 값이다. 그 원장 금액에서 나온 분개에만 쓴다)
    basis: Literal["ledger", "document", "ledger_role"]
    txn_ids: list[str] = Field(default_factory=list)
    evidence: list[Quote] = Field(default_factory=list)


class Finding(BaseModel):
    """주장 하나에 대한 판정."""

    assertion: Assertion
    finding_id: str | None = None  # 같은 주장·거래의 별도 분개를 구별하는 실행 내 식별자
    scope: Literal["transaction", "contract"] = "transaction"
    status: FindingStatus
    txn_ids: list[str] = Field(min_length=1)
    summary: str = Field(min_length=1)
    evidence: list[Quote] = Field(default_factory=list)  # 원문 대조를 통과한 인용
    documents: list[str] = Field(default_factory=list)  # 근거 문서 파일명
    missing_item: str | None = None  # 자료 부족일 때 무엇이 필요한가
    judgment_point: str | None = None  # 판단 필요일 때 결론이 갈리는 지점 (사실은 있고 해석이 갈림)
    expected: str | None = None
    recorded: str | None = None
    main_entry: str | None = None
    journal_entry: JournalEntry | None = None
    account_bases: list[AccountBasis] = Field(default_factory=list)
    treatment_relation: Literal["same", "different", "unknown"] | None = None
    recorded_account: str | None = None
    recorded_basis: Literal["ledger", "document", "ledger_role", "not_applicable"] | None = None
    condition_assessment: Literal["fulfilled", "violated", "unknown", "not_applicable"] | None = None
    # 조건 판단의 근거 종류: 원문이 결산일 기준 상태를 직접 적었는지, 충족 기록이 보이지 않을 뿐인지
    condition_evidence: Literal["direct_statement", "absence_of_record", "not_applicable"] | None = None
    entry_scope: Literal["entire_selected_ledger_amount", "partial", "measurement", "not_applicable"] | None = None
    occurrence_basis: Literal["duplicate_underlying_event", "contradictory_performance", "missing_performance_fact", "not_applicable"] | None = None
    shared_event_id: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Finding:
        if self.status == "insufficient" and not (self.missing_item or "").strip():
            raise ValueError("자료 부족에는 필요한 자료(missing_item)가 있어야 합니다.")
        if self.status != "insufficient" and self.missing_item:
            raise ValueError("missing_item은 자료 부족에만 둡니다.")
        if (self.status == "judgment") != bool((self.judgment_point or "").strip()):
            raise ValueError("judgment_point는 판단 필요에만, 판단 필요에는 반드시 둡니다.")
        return self


class ReviewAttempt(BaseModel):
    """검토 단위의 질문 한 번: 응답 요약과 코드 검증이 돌려준 이유 (원인 진단용 기록, 판정에는 쓰지 않는다)."""

    attempt: int
    findings: list[dict] = Field(default_factory=list)  # 상태·주장·거래·계산 종류·인용(앞부분)과 원문 확인 여부
    need_documents: list[str] = Field(default_factory=list)
    feedback: list[str] = Field(default_factory=list)  # 다시 물은 이유, 마지막 시도면 버리거나 넘긴 기록
    call_error: str | None = None
    stage: str | None = None  # "calc"면 금액 계산만 물은 호출 (없으면 판정 호출)


class BundleReview(BaseModel):
    """검토 단위 하나 (계약 묶음, 또는 계약서 없이 증빙만 있는 거래처) 의 결과."""

    review_id: str = Field(min_length=1)
    contract_no: str | None = None
    counterparty_names: list[str] = Field(min_length=1)
    txn_ids: list[str] = Field(min_length=1)
    documents: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    needs_human: str | None = None  # 에이전트 판단이 검증을 통과하지 못하는 등 사람이 봐야 하는 이유
    warnings: list[str] = Field(default_factory=list)
    attempts: list[ReviewAttempt] = Field(default_factory=list)  # 시도별 기록 (이전 결과에는 없음)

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
# done: 코드가 계산함 / review: 코드 검증과 끝까지 엇갈려 금액 미확정 (회계사 확인)
CalcStatus = Literal["done", "review"]
# 4번(통제 검수)이 다시 계산할 수 있는 연산 (changhoon_review.models.CalculationOperation 안의 것만)
Operation = Literal["sum_transactions", "multiply", "divide", "subtract", "source_value", "add", "allocate",
                    "present_value", "effective_interest", "lower_of_cost_nrv", "expected_value",
                    "recoverable_shortfall"]


class CalcInput(BaseModel):
    """계산에 쓴 값 하나와 그 출처 (원장 거래, 원문, 앞 단계 결과)."""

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
    final: bool = False  # 이 단계의 결과가 곧 수정 금액
    input_refs: dict[str, int] = Field(default_factory=dict)  # 입력 경로 → 앞선 계산 단계 번호 (1부터)


class Adjustment(BaseModel):
    """오류 의심 판정 하나의 수정 금액."""

    calc_id: str = Field(min_length=1)
    finding_id: str | None = None
    journal_entry: JournalEntry | None = None
    review_id: str
    assertion: Assertion
    txn_ids: list[str] = Field(min_length=1)
    status: CalcStatus
    formula: str = ""
    inputs: list[CalcInput] = Field(default_factory=list)
    amount: int | None = None
    steps: list[Step] = Field(default_factory=list)
    effect: str = ""  # 회계 영향 한 줄

    @model_validator(mode="after")
    def validate_status(self) -> Adjustment:
        if self.status == "done" and self.amount is None:
            raise ValueError("계산됨에는 금액이 있어야 합니다.")
        return self


class ContractReviewResult(BaseModel):
    """2번 노드의 최종 출력."""

    reviews: list[BundleReview]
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
