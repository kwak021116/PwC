"""2번 결과 → 3·4번 입력(ReviewPackage). 검토 단위마다 갈 곳을 정한다. LLM을 쓰지 않는다.

| 갈 곳 | 조건 |
| --- | --- |
| 저장만 (종결) | 모든 판정이 적정 |
| 사람 검토 (검토 필요) | 2번이 검토 단위를 넘김(needs_human), 판단 필요 판정 (사실은 있고 해석이 갈림), 코드 검증과 끝까지 엇갈린 오류 의심 |
| 사람 검토 (판단 보류) | 자료 부족 판정 (자료요청) |
| 3·4번 | 오류 의심 판정 (수정 금액 계산 완료) |

3·4번 입력은 원장 하나·거래처 하나 단위(Case)라서, 검토 단위를 (원장, 거래처)로 나눈다.
수정 금액은 2번 계산 단계(steps)를 3·4번 계산 형식(CalculationBundle)으로 옮겨, 4번이 같은 연산으로 다시 계산하게 한다.
인용은 4번이 원본 PDF에서 다시 찾으므로 원문 그대로의 구간으로 바꿔 넘긴다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from changhoon_review.models import (
    CalculationBundle,
    CalculationResultInput,
    CaseInput,
    EvidenceReference,
    EvidenceReviewInput,
    ReviewPackage,
    TransactionInput,
)

from ..contract_review_schema import (
    ASSERTION_LABELS,
    STATUS_LABELS,
    Adjustment,
    BundleReview,
    ContractReviewResult,
    Finding,
    Quote,
)
from ..schema import Transaction

PageText = Callable[[str, int], str | None]  # (파일명, 쪽) → 원문
# 사람 검토 항목의 상태: 검토 필요(결론을 확인) / 판단 보류(자료가 있어야 결론을 낼 수 있음)
REVIEW, HOLD = "review", "hold"


@dataclass
class Routed:
    packages: list[ReviewPackage] = field(default_factory=list)
    human: list[dict] = field(default_factory=list)  # 3·4번을 거치지 않고 사람에게
    closed: list[dict] = field(default_factory=list)  # 모두 적정


# ── 인용 → 원문 구간 ──────────────────────────────────────────────────
def _fragments(text: str) -> list[str]:
    """2번 원문 대조와 같은 규칙으로 인용을 조각낸다 (표의 칸을 이어 적은 인용)."""
    parts = [p.strip() for p in re.split(r"[;|/\n…]+|\.{3,}|,\s+", text) if p.strip()]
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
        # 연속 원문은 표의 열·0원·계정명을 포함한 하나의 근거로 유지한다.
        whole = source_span(q.text, page) if page is not None else None
        parts = [whole] if whole else _fragments(q.text)
        if not whole and page is not None:
            # 불연속 인용도 원문 순서대로 찾아 하나의 구간으로 묶는다. 짧은 숫자를 다른 행에서 찾지 않는다.
            chars = [(c.casefold(), i) for i, c in enumerate(page) if not c.isspace()]
            body = "".join(c for c, _ in chars)
            cursor, start, end = 0, None, None
            for part in parts:
                key = "".join(c.casefold() for c in part if not c.isspace())
                at = body.find(key, cursor)
                if at < 0:
                    start = None
                    break
                start = at if start is None else start
                end = cursor = at + len(key)
            if start is not None and end is not None:
                span = page[chars[start][1]:chars[end-1][1]+1]
                parts = [span] if len(span) <= max(512, 4*len(q.text)) else [q.text]
            else:
                parts = [q.text]  # 순서를 입증하지 못하면 인용을 보존해 검수에서 실패하게 한다.
        ids = []
        for frag in parts:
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
           "txn_ids": f.txn_ids, "scope": f.scope}
    if f.missing_item:
        row["missing_item"] = f.missing_item
    if f.judgment_point:
        row["judgment_point"] = f.judgment_point
    for name in ("expected", "recorded", "main_entry", "recorded_account", "recorded_basis", "condition_assessment", "condition_evidence", "entry_scope", "occurrence_basis", "shared_event_id"):
        if getattr(f, name) is not None:
            row[name] = getattr(f, name)
    for name in ("finding_id", "journal_entry", "account_bases", "treatment_relation"):
        value = f.model_dump(mode="json")[name]
        if value is not None:
            row[name] = value
    return row


def adjustment_key(review_id: str, f: Finding | Adjustment) -> tuple:
    return review_id, f.assertion, tuple(f.txn_ids), f.finding_id


def _calculation(adjs: list[Adjustment], case_ids: set[str],
                 finding_refs: dict[str, list[str]] | None = None) -> CalculationBundle:
    """계산 단계 → 3·4번 계산 결과. Case 밖 거래를 쓰는 계산은 넘기지 않는다 (4번이 Case 원장으로 다시 계산한다)."""
    results = []
    for a in adjs:
        if not set(a.txn_ids) <= case_ids:
            continue
        if not any(s.final for s in a.steps):  # 원문 금액·차감·추정 측정: 4번 연산으로 끝까지 다시 계산할 수 없음
            results.append(CalculationResultInput(
                calculation_id=a.calc_id, name=a.effect, status="Skipped", formula=a.formula, result=a.amount,
                explanation="4번 연산으로 다시 계산할 수 없는 식 · "
                            + ", ".join(f"{i.name} {i.value}" for i in a.inputs)))
            continue
        for k, step in enumerate(a.steps, start=1):
            results.append(CalculationResultInput(
                calculation_id=f"{a.calc_id}-{k}", name=step.name, status="Completed", operation=step.operation,
                inputs=step.inputs, formula=a.formula, result=step.result,
                source_transaction_ids=[i for i in step.txn_ids if i in case_ids],
                finding_id=a.finding_id,
                journal_entry=a.journal_entry.model_dump() if a.journal_entry else None,
                evidence_reference_ids=(finding_refs or {}).get(a.finding_id or "", []),
                input_calculation_ids={path: f"{a.calc_id}-{index}" for path, index in step.input_refs.items()},
                explanation=f"{a.effect}" + (" · 수정 금액" if step.final else "")))
    status = "Completed" if results and all(r.status == "Completed" for r in results) else "Skipped"
    return CalculationBundle(status=status, required=bool(results), results=results)


def _package(case_id: str, r: BundleReview, txns: list[Transaction], findings: list[Finding],
             page_text: PageText, closing: date, run_id: str | None,
             adjs: list[Adjustment] | None = None) -> ReviewPackage:
    refs = _Refs(case_id, page_text)
    finding_refs = {}
    for f in findings:
        ids = []
        for q in f.evidence:
            ids.extend(refs.add(q, f"{ASSERTION_LABELS[f.assertion]} 근거 인용"))
        if f.finding_id:
            finding_refs[f.finding_id] = list(dict.fromkeys(ids))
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
                                            conditions=[], missing_items=[], notes=notes),
        calculation=_calculation(adjs or [], {t.txn_id for t in txns}, finding_refs),
    )


def route(txns: list[Transaction], review: ContractReviewResult, closing: date, page_text: PageText,
          run_id: str | None = None) -> Routed:
    by_id = {t.txn_id: t for t in txns}
    calcs = {adjustment_key(a.review_id, a): a for a in review.adjustments}
    out = Routed()
    for n, r in enumerate(review.reviews, start=1):
        flagged = [f for f in r.findings if f.status != "ok"]
        base = {"review_id": r.review_id, "txn_ids": r.txn_ids}
        if r.needs_human:  # 읽기 실패 등 검토 단위 전체를 믿을 수 없음
            out.human.append({**base, "state": REVIEW, "reason": r.needs_human,
                              "findings": [finding_row(f) for f in flagged]})
            continue
        if not flagged:
            out.closed.append(base)
            continue
        waiting = [f for f in flagged if f.status == "insufficient"]
        if waiting:
            items = dict.fromkeys(f.missing_item for f in waiting if f.missing_item)
            out.human.append({**base, "state": HOLD, "reason": "자료요청: " + "; ".join(items),
                              "findings": [finding_row(f) for f in waiting]})
        judged = [f for f in flagged if f.status == "judgment"]
        if judged:  # 사실은 있고 해석이 갈림: 회계사가 정한다
            out.human.append({**base, "state": REVIEW,
                              "reason": "판단 필요: " + "; ".join(dict.fromkeys(f.judgment_point or "" for f in judged)),
                              "findings": [finding_row(f) for f in judged]})
        issues = [f for f in flagged if f.status == "issue"]
        # LLM은 오류를 유지했는데 코드 검증(원장 확인·금액식·전제)을 끝까지 통과하지 못함: 통과시키지 않고 회계사가 확인
        unsure = [f for f in issues if (a := calcs.get(adjustment_key(r.review_id, f))) and a.status == "review"]
        # 검증되지 않은 부수 분개가 검증된 주 분개의 계산 상태를 덮지 않도록 기존 인계 경계를 유지한다.
        if unsure:
            notes = dict.fromkeys(calcs[adjustment_key(r.review_id, f)].formula[:160] for f in unsure)
            out.human.append({**base, "state": REVIEW, "reason": "오류 의심, 코드 검증과 엇갈림 (회계사 확인): "
                              + "; ".join(notes), "findings": [finding_row(f) for f in unsure]})
        issues = [f for f in issues if f not in unsure]
        if not issues:
            continue
        groups: dict[tuple[str, str], list[Transaction]] = {}
        for i in dict.fromkeys(i for f in issues for i in f.txn_ids):
            t = by_id[i]
            groups.setdefault((t.ledger, t.counterparty_code), []).append(t)
        for k, ((ledger, _), rows) in enumerate(groups.items(), start=1):
            case_id = f"CR{n:03d}" + (f"-{k}{ledger}" if len(groups) > 1 else "")
            ids = {t.txn_id for t in rows}
            fs = [f for f in issues if ids & set(f.txn_ids)]
            # 같은 주장·같은 거래의 판정이 둘이면 같은 계산을 가리킨다: 한 번만 넘긴다 (calculation_id 중복 방지)
            adjs = list({calcs[k].calc_id: calcs[k] for f in fs
                         if (k := adjustment_key(r.review_id, f)) in calcs}.values())
            out.packages.append(_package(case_id, r, rows, fs, page_text, closing, run_id, adjs))
    return out
