"""연결 목록 → MatchingResult (거래별 상태, 계약 묶음, 자료요청)."""

from __future__ import annotations

from collections import defaultdict

from ..matching_schema import (
    ContractBundle,
    DocumentFacts,
    DocumentRef,
    MatchBasis,
    MatchingResult,
    TxnMatch,
)
from ..schema import Transaction
from .link import Link


def document_ref(file_name: str, page: int | None, facts: dict[str, DocumentFacts],
                 contract_nos: set[str] | frozenset[str] = frozenset()) -> DocumentRef:
    """문서 역할은 에이전트가 정한 종류를 따르되, 문서번호가 원장 계약번호와 같으면 그 계약서로 본다."""
    f = facts.get(file_name)
    number = f.document_no if f else None
    role = "contract" if number and number in contract_nos else (f.role if f else "unknown")
    return DocumentRef(file_name=file_name, page=page, role=role, document_no=number,
                       title=f.title if f else None, issued_date=f.issued_date if f else None)


def _contract_no(t: Transaction, refs: list[DocumentRef], facts: dict[str, DocumentFacts]) -> str | None:
    """원장 계약번호 → 연결된 계약서의 계약번호(하나일 때) → 계약서 문서번호·파일명."""
    if t.contract_no:
        return t.contract_no
    contracts = [r for r in refs if r.role == "contract"]
    nos = {c for r in contracts for c in (facts[r.file_name].contract_nos if r.file_name in facts else [])}
    if len(nos) == 1:
        return nos.pop()
    if contracts:
        return contracts[0].document_no or contracts[0].file_name
    return None


def assemble(
    txns: list[Transaction], links: list[Link], facts: dict[str, DocumentFacts],
) -> MatchingResult:
    by_txn: dict[str, list[Link]] = defaultdict(list)
    for link in links:
        by_txn[link.txn_id].append(link)
    policy_files = sorted(f for f, d in facts.items() if d.kind == "policy")
    ledger_contracts = {t.contract_no for t in txns if t.contract_no}

    matches: dict[str, TxnMatch] = {}
    for t in txns:
        refs: dict[tuple[str, int | None], DocumentRef] = {}
        basis: dict[tuple[str, str], MatchBasis] = {}
        for link in by_txn.get(t.txn_id, []):
            if link.file_name in policy_files:
                continue  # 공통 문서는 거래별이 아니라 common_documents로
            refs.setdefault((link.file_name, link.page),
                            document_ref(link.file_name, link.page, facts, ledger_contracts))
            basis.setdefault((link.method, link.detail),
                             MatchBasis(method=link.method, detail=f"{link.file_name}: {link.detail}"))
        docs = list(refs.values())
        has_contract = any(d.role == "contract" for d in docs)
        has_evidence = any(d.role == "evidence" for d in docs)
        if has_contract and has_evidence:
            status, note = "linked", None
        elif has_contract or has_evidence:
            status, note = "partial", "이행 증빙 없음" if has_contract else "계약서 없음"
        else:
            status = "missing"
            note = "연결된 문서의 역할을 알 수 없음" if docs else "연결된 계약서·증빙 없음"
        matches[t.txn_id] = TxnMatch(
            txn_id=t.txn_id, ledger=t.ledger, contract_no=_contract_no(t, docs, facts), documents=docs,
            status=status, basis=list(basis.values()) if status != "missing" else [], note=note,
        )

    groups: dict[str, list[Transaction]] = defaultdict(list)
    unbundled, requests = [], []
    for t in txns:
        m = matches[t.txn_id]
        if m.needs_data_request:
            requests.append(m)
        elif m.has_contract:
            groups[m.contract_no or ""].append(t)
        else:
            unbundled.append(m)

    bundles = []
    for contract_no, group in groups.items():
        ms = [matches[t.txn_id] for t in group]
        docs = {(d.file_name, d.page): d for m in ms for d in m.documents}.values()
        bundles.append(ContractBundle(
            contract_no=contract_no, counterparty_names=sorted({t.counterparty_name for t in group}),
            contract_documents=[d for d in docs if d.role == "contract"],
            evidence_documents=[d for d in docs if d.role == "evidence"],
            transactions=group, matches=ms,
        ))
    linked_files = {link.file_name for link in links}
    # 어느 거래에도 연결되지 않은 문서는 조용히 버리지 않고 사람 검토로 올린다
    unlinked = [document_ref(f, None, facts, ledger_contracts) for f in sorted(facts)
                if f not in linked_files and f not in policy_files]
    return MatchingResult(
        bundles=bundles, data_requests=requests, unbundled=unbundled, unlinked_documents=unlinked,
        common_documents=[document_ref(f, None, facts) for f in policy_files],
        total_transactions=len(txns),
    )
