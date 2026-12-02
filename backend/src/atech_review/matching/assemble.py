"""연결 목록 → MatchingResult (거래별 상태, 계약 묶음, 자료요청)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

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


def _contract_groups(files: list[str], facts: dict[str, DocumentFacts]) -> list[set[str]]:
    """계약번호(본문의 계약번호, 문서 자신의 번호)를 하나라도 함께 가진 계약 문서끼리 한 계약으로 묶는다."""
    parent = {f: f for f in files}

    def root(f: str) -> str:
        while parent[f] != f:
            parent[f] = parent[parent[f]]
            f = parent[f]
        return f

    owner: dict[str, str] = {}
    for f in files:
        d = facts.get(f)
        for no in set(d.contract_nos if d else []) | ({d.document_no} if d and d.document_no else set()):
            if no in owner:
                parent[root(f)] = root(owner[no])
            else:
                owner[no] = f
    # 변경계약은 원계약 번호에 꼬리를 붙인 번호를 쓰기도 한다 (D-P-202-2026 → D-P-202-2026-AM1).
    # 변경 문서 본문에 원계약 번호가 따로 뽑히지 않아도 같은 계약으로 묶는다. 꼬리는 "-" 뒤 영문·숫자로 시작해야 한다.
    for no, f in owner.items():
        for base, g in owner.items():
            if no != base and re.fullmatch(re.escape(base) + r"[-_ ][A-Za-z0-9]{1,6}", no):
                parent[root(f)] = root(g)
    groups: dict[str, set[str]] = defaultdict(set)
    for f in files:
        groups[root(f)].add(f)
    return list(groups.values())


def _group_no(files: set[str], group: list[Transaction], facts: dict[str, DocumentFacts]) -> str:
    """묶음의 계약번호: 원장 거래에 적힌 계약번호 → 계약 문서의 번호 → 파일명."""
    numbers = {no for f in files if f in facts for no in [*facts[f].contract_nos, facts[f].document_no] if no}
    ledger = Counter(t.contract_no for t in group if t.contract_no in numbers)
    if ledger:
        return ledger.most_common(1)[0][0]
    for f in sorted(files):
        d = facts.get(f)
        if d and (d.document_no or d.contract_nos):
            return d.document_no or d.contract_nos[0]
    return sorted(files)[0]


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

    unbundled = [matches[t.txn_id] for t in txns
                 if not matches[t.txn_id].needs_data_request and not matches[t.txn_id].has_contract]
    requests = [matches[t.txn_id] for t in txns if matches[t.txn_id].needs_data_request]

    # 계약 1건 = 계약번호가 이어지는 계약 문서들 (원계약 + 변경계약). 계약마다 묶음이 하나씩 생긴다 (거래 0건이어도).
    contract_files = [f for f in sorted(facts) if f not in policy_files
                      and document_ref(f, None, facts, ledger_contracts).role == "contract"]
    bundles = []
    for files in _contract_groups(contract_files, facts):
        group = [t for t in txns if any(d.role == "contract" and d.file_name in files
                                        for d in matches[t.txn_id].documents)]
        ms = [matches[t.txn_id] for t in group]
        evidence = {(d.file_name, d.page): d for m in ms for d in m.documents if d.role == "evidence"}
        other = {(d.file_name, d.page): d for m in ms for d in m.documents if d.role == "unknown"}  # 2번도 보게 한다
        names = sorted({t.counterparty_name for t in group}) or sorted(
            {n for f in files for n in facts[f].counterparties})
        bundles.append(ContractBundle(
            contract_no=_group_no(files, group, facts), counterparty_names=names,
            contract_documents=[document_ref(f, None, facts, ledger_contracts) for f in sorted(files)],
            evidence_documents=list(evidence.values()), other_documents=list(other.values()),
            transactions=group, matches=ms,
        ))
    bundles.sort(key=lambda b: b.contract_no)
    linked_files = {link.file_name for link in links}
    # 어느 거래에도 연결되지 않은 문서는 조용히 버리지 않고 사람 검토로 올린다 (계약 문서는 거래 0건 묶음으로 보인다)
    unlinked = [document_ref(f, None, facts, ledger_contracts) for f in sorted(facts)
                if f not in linked_files and f not in policy_files and f not in contract_files]
    return MatchingResult(
        bundles=bundles, data_requests=requests, unbundled=unbundled, unlinked_documents=unlinked,
        common_documents=[document_ref(f, None, facts) for f in policy_files],
        total_transactions=len(txns),
    )
