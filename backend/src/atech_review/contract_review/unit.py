"""검토 단위: 1번 매칭 결과를 2번이 검토할 묶음으로 나눈다."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ..matching_schema import AccountingContext, MatchingResult, TxnMatch
from ..schema import Transaction


@dataclass
class ReviewUnit:
    """검토 단위: 계약 묶음 하나, 또는 계약서 없이 증빙만 있는 거래처 하나."""

    review_id: str
    contract_no: str | None
    counterparty_names: list[str]
    txns: list[Transaction]
    matches: dict[str, TxnMatch]
    contract_files: list[str] = field(default_factory=list)
    evidence_files: list[str] = field(default_factory=list)
    own_files: list[str] = field(default_factory=list)  # 이 검토 단위에만 연결된 증빙
    accounting_contexts: list[AccountingContext] = field(default_factory=list)

    @property
    def documents(self) -> list[str]:
        return self.contract_files + self.evidence_files


def build_units(txns: list[Transaction], matching: MatchingResult) -> list[ReviewUnit]:
    """계약 묶음은 그대로, 계약서 없이 증빙만 있는 거래는 거래처별로 묶는다.

    거래 0건 계약 묶음은 판정할 거래가 없으므로 검토 단위로 만들지 않는다 (1번 결과에 남아 사람 검토로 간다).
    """
    by_id = {t.txn_id: t for t in txns}
    units = [ReviewUnit(
        review_id=f"계약 {b.contract_no}", contract_no=b.contract_no, counterparty_names=b.counterparty_names,
        txns=b.transactions, matches={m.txn_id: m for m in b.matches},
        contract_files=sorted({d.file_name for d in b.contract_documents}),
        evidence_files=sorted({d.file_name for d in [*b.evidence_documents, *b.other_documents]}
                              | {c.file_name for c in b.accounting_contexts}),
        accounting_contexts=b.accounting_contexts,
    ) for b in matching.bundles if b.transactions]
    groups: dict[str, list] = defaultdict(list)
    for m in matching.unbundled:
        groups[by_id[m.txn_id].counterparty_name].append(m)
    for name, ms in sorted(groups.items()):
        units.append(ReviewUnit(
            review_id=f"증빙만 {name}", contract_no=None, counterparty_names=[name],
            txns=[by_id[m.txn_id] for m in ms], matches={m.txn_id: m for m in ms},
            evidence_files=sorted({d.file_name for m in ms for d in m.documents if d.role in ("evidence", "unknown")}),
        ))
    used = Counter(f for u in units for f in u.evidence_files)
    for u in units:
        u.own_files = [f for f in u.evidence_files if used[f] == 1]
    return units
