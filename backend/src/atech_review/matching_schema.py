"""1번 매칭 Agent의 출력 구조 (거래 ↔ 계약서·증빙).

2번 계약·증빙 검토 Agent는 이 결과를 계약서 단위(ContractBundle)로 받아 전수 검토한다.
매칭은 Code가 먼저 하고(연결표·계약번호·거래처·금액·날짜), 남은 거래만 LLM이 제안한다.
LLM이 제안한 매칭도 Code가 문서 존재·계약번호 일치를 검증한 뒤에만 채택한다.

상태 (MatchStatus)
- linked   연결됨: 계약서와 이행 증빙이 모두 연결되고 상충이 없다
- partial  일부만: 계약서나 이행 증빙 중 하나만 있다
- missing  없음:   연결된 문서가 없다              → 자료요청
- conflict 상충:   원장과 문서(또는 연결표)의 값이 서로 다르다 → 자료요청
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .schema import Ledger, Transaction

MatchStatus = Literal["linked", "partial", "missing", "conflict"]
MATCH_STATUS_LABELS: dict[str, str] = {
    "linked": "연결됨",
    "partial": "일부만",
    "missing": "없음",
    "conflict": "상충",
}
DATA_REQUEST_STATUSES: frozenset[str] = frozenset({"missing", "conflict"})

# 문서의 역할. 2번이 계약 조건(contract)과 이행 사실(evidence)을 구분해 읽는다.
# policy = 회사 회계정책·결산범위처럼 모든 거래에 공통으로 붙는 문서
DocumentRole = Literal["contract", "evidence", "policy", "unknown"]

# 매칭 근거. 강한 순서: link_table > contract_no > counterparty_amount_date > llm
MatchMethod = Literal["link_table", "contract_no", "counterparty_amount_date", "llm"]


class DocumentRef(BaseModel):
    """매칭된 문서 한 건 (파일 + 페이지). 문서목록.csv가 있으면 문서번호·문서명·작성일을 채운다."""

    file_name: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    role: DocumentRole
    document_no: str | None = None
    title: str | None = None
    issued_date: date | None = None


class MatchBasis(BaseModel):
    """이 매칭을 정한 근거 한 개 (추적·검증용)."""

    method: MatchMethod
    detail: str = Field(min_length=1)  # 예: "거래_증빙연결.csv 3행", "원장 계약번호 = 문서번호"


class Conflict(BaseModel):
    """원장 값과 문서(또는 연결표) 값이 다른 항목. 2번 검토 전에 자료요청으로 보낸다."""

    field: Literal["contract_no", "counterparty_name", "amount", "date", "quantity", "document"]
    ledger_value: str | None
    document_value: str | None
    source: str = Field(min_length=1)  # 상충을 발견한 문서·연결표 위치


class TxnMatch(BaseModel):
    """거래 1건의 매칭 결과."""

    txn_id: str = Field(min_length=1)
    ledger: Ledger
    contract_no: str | None = None  # 확정된 계약번호 (상충이면 원장 값)
    documents: list[DocumentRef] = Field(default_factory=list)
    status: MatchStatus
    basis: list[MatchBasis] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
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
        if self.status == "conflict":
            if not self.conflicts:
                raise ValueError(f"{self.txn_id}: conflict에는 상충 항목이 필요합니다.")
            return self
        if self.conflicts:
            raise ValueError(f"{self.txn_id}: 상충 항목이 있으면 status는 conflict여야 합니다.")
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
    """2번이 한 번에 검토하는 단위 = 계약서 1건 + 그 계약에 연결된 모든 거래·증빙."""

    contract_no: str = Field(min_length=1)
    counterparty_names: list[str] = Field(min_length=1)
    contract_documents: list[DocumentRef] = Field(min_length=1)
    evidence_documents: list[DocumentRef] = Field(default_factory=list)
    transactions: list[Transaction] = Field(min_length=1)
    matches: list[TxnMatch] = Field(min_length=1)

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
        if [m.txn_id for m in self.matches] != self.txn_ids:
            raise ValueError(f"{self.contract_no}: matches와 transactions의 거래 순서가 같아야 합니다.")
        for m in self.matches:
            if m.contract_no != self.contract_no:
                raise ValueError(f"{m.txn_id}: 다른 계약({m.contract_no})의 거래가 묶였습니다.")
            if m.needs_data_request:
                raise ValueError(f"{m.txn_id}: {m.status} 거래는 묶음이 아니라 자료요청으로 보냅니다.")
        return self


class MatchingResult(BaseModel):
    """1번 매칭 Agent의 최종 출력."""

    bundles: list[ContractBundle]  # 2번 검토 대상 (linked·partial)
    data_requests: list[TxnMatch] = Field(default_factory=list)  # missing·conflict → 자료요청
    unbundled: list[TxnMatch] = Field(default_factory=list)  # 계약서 없이 증빙만 있는 partial
    common_documents: list[DocumentRef] = Field(default_factory=list)  # 회계정책 등 공통 문서
    total_transactions: int = Field(ge=0)  # 원장 전체 거래 수 (누락 검증용)

    @property
    def all_matches(self) -> list[TxnMatch]:
        return [m for b in self.bundles for m in b.matches] + self.unbundled + self.data_requests

    @property
    def stats(self) -> dict[str, int]:
        counts = Counter(m.status for m in self.all_matches)
        return {MATCH_STATUS_LABELS[s]: counts.get(s, 0) for s in MATCH_STATUS_LABELS}

    @model_validator(mode="after")
    def validate_coverage(self) -> MatchingResult:
        ids = [m.txn_id for m in self.all_matches]
        dup = sorted(t for t, n in Counter(ids).items() if n > 1)
        if dup:
            raise ValueError(f"한 거래가 여러 곳에 들어갔습니다: {dup[:5]}")
        if len(ids) != self.total_transactions:
            raise ValueError(f"매칭 결과 {len(ids)}건 ≠ 원장 {self.total_transactions}건 (누락 없이 전수여야 합니다).")
        if any(not m.needs_data_request for m in self.data_requests):
            raise ValueError("data_requests에는 missing·conflict만 둡니다.")
        if any(m.status != "partial" or m.has_contract for m in self.unbundled):
            raise ValueError("unbundled에는 계약서 없는 partial만 둡니다.")
        if any(d.role != "policy" for d in self.common_documents):
            raise ValueError("common_documents에는 policy 문서만 둡니다.")
        return self
