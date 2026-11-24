"""1번 매칭 Agent의 출력 구조 (거래 ↔ 계약서·증빙).

2번 계약·증빙 검토 Agent는 이 결과를 계약서 단위(ContractBundle)로 받아 전수 검토한다.
에이전트가 문서를 공통 형식으로 해석하고, Code가 값(전표번호·계약번호·거래처·금액·날짜)을 비교해 잇는다.
Code가 정하지 못한 건만 에이전트가 고르고, 그 답도 Code가 후보·합계·기간을 검증한 뒤에만 채택한다.

상태 (MatchStatus)
- linked   연결됨: 계약서와 이행 증빙이 모두 연결됐다
- partial  일부만: 계약서나 이행 증빙 중 하나만 있다
- missing  없음:   연결된 문서가 없다 → 자료요청
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .schema import Ledger, Transaction

MatchStatus = Literal["linked", "partial", "missing"]
MATCH_STATUS_LABELS: dict[str, str] = {
    "linked": "연결됨",
    "partial": "일부만",
    "missing": "없음",
}
DATA_REQUEST_STATUSES: frozenset[str] = frozenset({"missing"})

# 문서의 역할. 2번이 계약 조건(contract)과 이행 사실(evidence)을 구분해 읽는다.
# policy = 회사 회계정책·결산범위처럼 모든 거래에 공통으로 붙는 문서
DocumentRole = Literal["contract", "evidence", "policy", "unknown"]

# 매칭 근거. 강한 순서: txn_id > contract_no > counterparty_amount_date > period_sum > llm
MatchMethod = Literal["txn_id", "contract_no", "contract_term", "counterparty_amount_date", "period_sum", "llm"]

# 에이전트가 문서를 읽고 정하는 종류. 역할(DocumentRole)로 바꿔 쓴다.
DocumentKind = Literal["contract", "evidence", "summary", "policy", "other"]
KIND_TO_ROLE: dict[str, str] = {
    "contract": "contract",
    "evidence": "evidence",
    "summary": "evidence",
    "policy": "policy",
    "other": "unknown",
}


class DocumentLine(BaseModel):
    """거래 내역과 계약·기간 단위의 기장 상태를 구분한다. 0은 미상(None)이 아니다."""

    counterparty: str | None = None
    description: str | None = None
    amount: int | None = None
    quantity: int | None = None
    date: dt.date | None = None  # 필드 이름이 date라 타입은 dt.date로 쓴다
    period_from: dt.date | None = None
    period_to: dt.date | None = None
    # transaction: 거래·이행. accounting_state: 회계 기록. other: 그 밖의 업무 상태·숫자
    kind: Literal["transaction", "accounting_state", "contract_term", "other"] = "transaction"
    contract_no: str | None = None  # 이 행에 명시된 적용 계약
    scope_year: int | None = Field(default=None, ge=1, le=9999)  # 적용 연도 (작성연도가 아님)
    scope_quote: str | None = None  # 대상·상태를 함께 확인할 수 있는 원문 인용
    scope_context: list[str] = Field(default_factory=list)  # 적용 머리글의 원문. 행 인용과 별도로 검증
    scope_error: str | None = None  # 원문 검증 실패도 버리지 않고 검토로 남긴다

    @property
    def is_period(self) -> bool:
        return self.period_from is not None and self.period_to is not None


class DocumentFacts(BaseModel):
    """문서 1건을 공통 형식으로 해석한 결과. 에이전트가 뽑고, Code가 원문에 있는 값만 남긴다."""

    file_name: str = Field(min_length=1)
    kind: DocumentKind
    title: str | None = None
    document_no: str | None = None
    issued_date: date | None = None
    counterparties: list[str] = Field(default_factory=list)
    contract_nos: list[str] = Field(default_factory=list)
    term_from: date | None = None  # 계약서의 계약 기간
    term_to: date | None = None
    lines: list[DocumentLine] = Field(default_factory=list)
    txn_ids: list[str] = Field(default_factory=list)  # Code: 원문에서 찾은 원장 전표번호
    ledger_parties: list[str] = Field(default_factory=list)  # Code: 원문·파일명에서 찾은 원장 거래처 이름
    warnings: list[str] = Field(default_factory=list)  # Code 검증에서 버린 값
    read_error: str | None = None  # PDF를 읽지 못함 (연결에 쓰지 않는다)
    agent_error: str | None = None  # 에이전트 해석 실패 (원문의 전표번호로만 잇고, 종류는 모름)

    @property
    def role(self) -> DocumentRole:
        return KIND_TO_ROLE[self.kind]  # type: ignore[return-value]


class DocumentRef(BaseModel):
    """매칭된 문서 한 건 (파일 + 페이지). 문서번호·문서명·작성일은 문서 해석 결과에서 채운다."""

    file_name: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    role: DocumentRole
    document_no: str | None = None
    title: str | None = None
    issued_date: date | None = None


class MatchBasis(BaseModel):
    """이 매칭을 정한 근거 한 개 (추적·검증용)."""

    method: MatchMethod
    detail: str = Field(min_length=1)  # 예: "c.pdf: 문서 계약번호 K-1"


class AccountingContext(BaseModel):
    """거래 발생·이행 증빙과 별도로 연결한 기장 상태. 회계판정은 2번에서 한다."""

    file_name: str
    line: DocumentLine
    txn_ids: list[str]
    basis: str


class TxnMatch(BaseModel):
    """거래 1건의 매칭 결과."""

    txn_id: str = Field(min_length=1)
    ledger: Ledger
    contract_no: str | None = None  # 확정된 계약번호 (원장 값 우선)
    documents: list[DocumentRef] = Field(default_factory=list)
    status: MatchStatus
    basis: list[MatchBasis] = Field(default_factory=list)
    note: str | None = None  # 일부만·없음일 때 무엇이 빠졌는지

    @property
    def has_contract(self) -> bool:
        return any(d.role == "contract" for d in self.documents)

    @property
    def has_evidence(self) -> bool:
        return any(d.role == "evidence" for d in self.documents)

    @property
    def needs_data_request(self) -> bool:
        return self.status in DATA_REQUEST_STATUSES

    @model_validator(mode="after")
    def validate_status(self) -> TxnMatch:
        if self.status == "missing":
            if any(d.role in ("contract", "evidence") for d in self.documents):
                raise ValueError(f"{self.txn_id}: missing에는 계약서·증빙이 없어야 합니다.")
            return self
        if not self.basis:
            raise ValueError(f"{self.txn_id}: 연결된 거래에는 매칭 근거가 필요합니다.")
        both = self.has_contract and self.has_evidence
        if self.status == "linked" and not both:
            raise ValueError(f"{self.txn_id}: linked는 계약서와 이행 증빙이 모두 필요합니다.")
        if self.status == "partial":
            if both:
                raise ValueError(f"{self.txn_id}: 계약서·증빙이 모두 있으면 linked입니다.")
            if not (self.has_contract or self.has_evidence):
                raise ValueError(f"{self.txn_id}: partial에는 계약서나 증빙 중 하나가 필요합니다.")
        return self


class ContractBundle(BaseModel):
    """2번이 한 번에 검토하는 단위 = 계약 1건 + 그 계약에 이어진 모든 거래·증빙.

    계약 1건 = 계약번호가 이어지는 계약 문서들 (원계약 + 변경계약). 계약 수 = 묶음 수.
    거래가 0건인 묶음도 만든다 (매칭 실패 또는 미계상 의심). 여러 계약에 걸린 거래는 각 묶음에 모두 들어간다.
    """

    contract_no: str = Field(min_length=1)
    counterparty_names: list[str] = Field(default_factory=list)
    contract_documents: list[DocumentRef] = Field(min_length=1)
    evidence_documents: list[DocumentRef] = Field(default_factory=list)
    other_documents: list[DocumentRef] = Field(default_factory=list)  # 거래에 이어졌지만 종류를 정하지 못한 문서 (가격 승인서 등)
    transactions: list[Transaction] = Field(default_factory=list)
    accounting_contexts: list[AccountingContext] = Field(default_factory=list)
    matches: list[TxnMatch] = Field(default_factory=list)

    @property
    def txn_ids(self) -> list[str]:
        return [t.txn_id for t in self.transactions]

    @property
    def total_amount(self) -> int:
        return sum(t.amount for t in self.transactions)

    @model_validator(mode="after")
    def validate_bundle(self) -> ContractBundle:
        if any(d.role != "contract" for d in self.contract_documents):
            raise ValueError(f"{self.contract_no}: contract_documents에는 계약서만 둡니다.")
        if any(d.role != "evidence" for d in self.evidence_documents):
            raise ValueError(f"{self.contract_no}: evidence_documents에는 이행 증빙만 둡니다.")
        if any(d.role != "unknown" for d in self.other_documents):
            raise ValueError(f"{self.contract_no}: other_documents에는 종류를 정하지 못한 문서만 둡니다.")
        if [m.txn_id for m in self.matches] != self.txn_ids:
            raise ValueError(f"{self.contract_no}: matches와 transactions의 거래 순서가 같아야 합니다.")
        for context in self.accounting_contexts:
            if context.line.kind not in {"accounting_state", "contract_term"} or not set(context.txn_ids) <= set(self.txn_ids):
                raise ValueError(f"{self.contract_no}: 기장 상태의 적용 범위가 계약 거래와 다릅니다.")
        files = {d.file_name for d in self.contract_documents}
        for m in self.matches:
            if m.needs_data_request:
                raise ValueError(f"{m.txn_id}: {m.status} 거래는 묶음이 아니라 자료요청으로 보냅니다.")
            if not any(d.role == "contract" and d.file_name in files for d in m.documents):
                raise ValueError(f"{m.txn_id}: 이 묶음의 계약 문서와 이어지지 않은 거래(다른 계약)가 묶였습니다.")
        return self


class MatchingResult(BaseModel):
    """1번 매칭 Agent의 최종 출력."""

    bundles: list[ContractBundle]  # 2번 검토 대상 (linked·partial)
    unlinked_documents: list[DocumentRef] = Field(default_factory=list)  # 어느 거래에도 연결되지 않은 문서 → 사람 검토
    data_requests: list[TxnMatch] = Field(default_factory=list)  # missing → 자료요청
    unbundled: list[TxnMatch] = Field(default_factory=list)  # 계약서 없이 증빙만 있는 partial
    common_documents: list[DocumentRef] = Field(default_factory=list)  # 회계정책 등 공통 문서
    total_transactions: int = Field(ge=0)  # 원장 전체 거래 수 (누락 검증용)

    @property
    def all_matches(self) -> list[TxnMatch]:
        """거래마다 한 번씩 (여러 묶음에 든 거래도 한 번)."""
        seen: dict[str, TxnMatch] = {}
        for m in [m for b in self.bundles for m in b.matches] + self.unbundled + self.data_requests:
            seen.setdefault(m.txn_id, m)
        return list(seen.values())

    @property
    def stats(self) -> dict[str, int]:
        counts = Counter(m.status for m in self.all_matches)
        return {MATCH_STATUS_LABELS[s]: counts.get(s, 0) for s in MATCH_STATUS_LABELS}

    @property
    def bundle_stats(self) -> dict[str, int]:
        ids = Counter(i for b in self.bundles for i in b.txn_ids)
        return {"묶음": len(self.bundles), "거래 0건 묶음": sum(not b.transactions for b in self.bundles),
                "여러 묶음에 든 거래": sum(n > 1 for n in ids.values())}

    @model_validator(mode="after")
    def validate_coverage(self) -> MatchingResult:
        in_bundles = {i for b in self.bundles for i in b.txn_ids}
        outside = [m.txn_id for m in self.unbundled + self.data_requests]
        dup = sorted({t for t, n in Counter(outside).items() if n > 1} | (set(outside) & in_bundles))
        if dup:
            raise ValueError(f"묶음 밖 거래가 여러 곳에 들어갔습니다: {dup[:5]}")
        if any(len(set(b.txn_ids)) != len(b.txn_ids) for b in self.bundles):
            raise ValueError("한 묶음에 같은 거래가 두 번 들어갔습니다.")
        n = len(in_bundles | set(outside))
        if n != self.total_transactions:
            raise ValueError(f"매칭 결과 {n}건 ≠ 원장 {self.total_transactions}건 (누락 없이 전수여야 합니다).")
        if any(not m.needs_data_request for m in self.data_requests):
            raise ValueError("data_requests에는 missing만 둡니다.")
        if any(m.status != "partial" or m.has_contract for m in self.unbundled):
            raise ValueError("unbundled에는 계약서 없는 partial만 둡니다.")
        if any(d.role != "policy" for d in self.common_documents):
            raise ValueError("common_documents에는 policy 문서만 둡니다.")
        return self
