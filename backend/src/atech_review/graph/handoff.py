"""2번 결과 → 3·4번 입력(ReviewPackage). 검토 단위마다 갈 곳을 정한다. LLM을 쓰지 않는다.

| 갈 곳 | 조건 |
| --- | --- |
| 저장만 (종결) | 모든 판정이 적정 |
| 사람 검토 | 2번이 검토 단위를 넘김(needs_human), 자료 부족 판정 (자료요청) |
| 3·4번 | 오류 의심 판정 |

임시 규칙이다. 어떤 판정을 3·4번으로 넘길지는 2번 재작업에서 다시 정한다 (docs/architecture.md).
3·4번 입력은 원장 하나·거래처 하나 단위(Case)라서, 검토 단위를 (원장, 거래처)로 나눈다.
인용은 4번이 원본 PDF에서 다시 찾으므로 원문 그대로의 구간으로 바꿔 넘긴다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from changhoon_review.models import (
    CalculationBundle,
    CaseInput,
    EvidenceReference,
    EvidenceReviewInput,
    ExtractedCondition,
    ReviewPackage,
    TransactionInput,
)

from ..contract_review_schema import (
    ASSERTION_LABELS,
    STATUS_LABELS,
    BundleReview,
    ContractReviewResult,
    ContractTerm,
    Finding,
    Quote,
)
from ..schema import Transaction

PageText = Callable[[str, int], str | None]  # (파일명, 쪽) → 원문


@dataclass
class Routed:
    packages: list[ReviewPackage] = field(default_factory=list)
    human: list[dict] = field(default_factory=list)  # 3·4번을 거치지 않고 사람에게
    closed: list[dict] = field(default_factory=list)  # 모두 적정


# ── 인용 → 원문 구간 ──────────────────────────────────────────────────
def _fragments(text: str) -> list[str]:
    """2번 원문 대조와 같은 규칙으로 인용을 조각낸다 (표의 칸을 이어 적은 인용)."""
    parts = [p.strip() for p in re.split(r"[;|/\n…]+|\.{3,}|,\s+", text) if len(re.sub(r"\s", "", p)) >= 4]
    return parts or [text]


def source_span(fragment: str, page: str) -> str | None:
    """공백을 무시하고 찾은 뒤, 원문 그대로의 구간을 돌려준다."""
    chars = [(c.casefold(), i) for i, c in enumerate(page) if not c.isspace()]
    body = "".join(c for c, _ in chars)
    key = "".join(c.casefold() for c in fragment if not c.isspace())
    at = body.find(key) if key else -1
    if at < 0:
        return None
    return page[chars[at][1]: chars[at + len(key) - 1][1] + 1]


class _Refs:
    """한 Case의 근거 인용 목록. 같은 구간은 한 번만."""

    def __init__(self, case_id: str, page_text: PageText):
        self.case_id, self.page_text = case_id, page_text
        self.items: list[EvidenceReference] = []
        self._ids: dict[tuple[str, int, str], str] = {}

    def add(self, q: Quote, summary: str) -> list[str]:
        if q.page is None:
            return []
        page = self.page_text(q.file_name, q.page)
        ids = []
        for frag in _fragments(q.text):
            span = source_span(frag, page) if page is not None else None
            text = span or frag  # 원문에서 못 찾으면 그대로 넘기고 4번 대조에 맡긴다
            key = (q.file_name, q.page, text)
            if key not in self._ids:
                self._ids[key] = f"{self.case_id}:E{len(self.items) + 1:02d}"
                self.items.append(EvidenceReference(reference_id=self._ids[key], filename=q.file_name,
                                                    page_number=q.page, quote=text, summary=summary))
            ids.append(self._ids[key])
        return ids


def _txn_input(t: Transaction) -> TransactionInput:
    return TransactionInput(
        txn_id=t.txn_id, date=t.date.isoformat(), amount=t.amount, ledger=t.ledger,
        counterparty_code=t.counterparty_code, counterparty_name=t.counterparty_name, item_name=t.item_name,
        account_name=t.account_name, memo=t.memo, ship_date=t.ship_date.isoformat() if t.ship_date else None,
        source=t.source.model_dump(mode="json"))


def finding_row(f: Finding) -> dict:
    row = {"assertion": ASSERTION_LABELS[f.assertion], "status": STATUS_LABELS[f.status], "summary": f.summary,
           "txn_ids": f.txn_ids, "decided_by": f.decided_by, "values": f.values}
    if f.missing_item:
        row["missing_item"] = f.missing_item
    return row


def _package(case_id: str, r: BundleReview, txns: list[Transaction], findings: list[Finding],
             terms: dict[str, ContractTerm], page_text: PageText, closing: date, run_id: str | None) -> ReviewPackage:
    refs = _Refs(case_id, page_text)
    term_refs: dict[str, list[str]] = {}
    for f in findings:
        for q in f.evidence:
            refs.add(q, f"{ASSERTION_LABELS[f.assertion]} 근거 인용")
        for t in dict.fromkeys([*f.term_ids, *f.sources.values()]):
            if t in terms and t not in term_refs:
                term_refs[t] = refs.add(terms[t].quote, terms[t].summary)
    conditions = []
    for t, ids in term_refs.items():
        term = terms[t]
        if not ids:
            continue
        if term.rate is not None:
            conditions.append(ExtractedCondition(condition_id=f"{case_id}:K{len(conditions) + 1:02d}",
                                                 name=f"율 · {term.summary[:40]}", value=str(term.rate),
                                                 interpretation="소수 (unit=ratio)", evidence_reference_ids=ids))
        if term.amount is not None:
            conditions.append(ExtractedCondition(condition_id=f"{case_id}:K{len(conditions) + 1:02d}",
                                                 name=f"금액 · {term.summary[:40]}", value=str(term.amount),
                                                 interpretation="원", evidence_reference_ids=ids))
    status = "Sufficient" if refs.items else "Insufficient"
    notes = [] if refs.items else ["판정 근거 인용이 없어 원문으로 확인할 수 없음"]
    flagged = sorted({f"{ASSERTION_LABELS[f.assertion]} {STATUS_LABELS[f.status]}" for f in findings})
    return ReviewPackage(
        run_id=run_id, closing_date=closing,
        case=CaseInput(
            case_id=case_id, perspective=f"{r.review_id} · {', '.join(flagged)}", ledger=txns[0].ledger,
            counterparty_code=txns[0].counterparty_code, counterparty_name=txns[0].counterparty_name,
            transactions=[_txn_input(t) for t in txns], txn_ids=[t.txn_id for t in txns],
            total_amount=sum(t.amount for t in txns), period_from=min(t.date for t in txns).isoformat(),
            period_to=max(t.date for t in txns).isoformat(), selection_reason="2번 계약·증빙 검토의 오류 의심",
            docs_to_check=r.documents, findings=[finding_row(f) for f in findings],
            facts={k: v for k, v in {"review_id": r.review_id, "contract_no": r.contract_no}.items() if v}),
        # 2번은 쟁점 유형이 아니라 주장별로 판정하므로 유형별 필수 근거 목록이 없다. 3·4번 형식 안에서
        # 유형별 필수 근거가 없는 범용 유형(evidence_only)으로 넘긴다 (3·4번 담당과 합의 필요)
        evidence_review=EvidenceReviewInput(status=status, review_type="evidence_only", references=refs.items,
                                            conditions=conditions, missing_items=[], notes=notes),
        # 금액 계산은 2번 재작업에서 위치를 정한다. 지금은 넘기지 않는다
        calculation=CalculationBundle(status="Skipped", required=False, results=[]),
    )


def route(txns: list[Transaction], review: ContractReviewResult, closing: date, page_text: PageText,
          run_id: str | None = None) -> Routed:
    by_id = {t.txn_id: t for t in txns}
    out = Routed()
    for n, r in enumerate(review.reviews, start=1):
        flagged = [f for f in r.findings if f.status != "ok"]
        base = {"review_id": r.review_id, "txn_ids": r.txn_ids}
        if r.needs_human:  # 읽기 실패 등 검토 단위 전체를 믿을 수 없음
            out.human.append({**base, "reason": r.needs_human, "findings": [finding_row(f) for f in flagged]})
            continue
        if not flagged:
            out.closed.append(base)
            continue
        waiting = [f for f in flagged if f.status == "insufficient"]
        if waiting:
            items = dict.fromkeys(f.missing_item for f in waiting if f.missing_item)
            out.human.append({**base, "reason": "자료요청: " + "; ".join(items),
                              "findings": [finding_row(f) for f in waiting]})
        issues = [f for f in flagged if f.status == "issue"]
        if not issues:
            continue
        terms = {t.term_id: t for t in [*r.terms, *review.common_terms]}
        groups: dict[tuple[str, str], list[Transaction]] = {}
        for i in dict.fromkeys(i for f in issues for i in f.txn_ids):
            t = by_id[i]
            groups.setdefault((t.ledger, t.counterparty_code), []).append(t)
        for k, ((ledger, _), rows) in enumerate(groups.items(), start=1):
            case_id = f"CR{n:03d}" + (f"-{k}{ledger}" if len(groups) > 1 else "")
            ids = {t.txn_id for t in rows}
            fs = [f for f in issues if ids & set(f.txn_ids)]
            out.packages.append(_package(case_id, r, rows, fs, terms, page_text, closing, run_id))
    return out
