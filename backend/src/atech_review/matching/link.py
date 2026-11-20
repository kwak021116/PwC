"""Code 연결: 해석된 값끼리 비교해 거래 ↔ 문서를 잇는다. 문서 형식에 의존하지 않는다.

근거 순서: 원문의 전표번호 > 계약번호(+금액·날짜) > 계약 기간 > 거래처+금액·수량·품목·날짜 > 거래처+기간 합계.
거래처 후보는 에이전트가 뽑은 이름과 Code가 원문·파일명에서 찾은 원장 거래처 이름을 함께 쓴다.
확정하지 못한 것은 Ambiguous로 남겨 에이전트 판단(resolve)으로 넘긴다.
거래-증빙 연결표는 쓰지 않는다 (실제 자료에는 없다). 평가 도구가 비교 기준으로만 읽는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from ..document_reader import normalize_match_text
from ..matching_schema import DocumentFacts, DocumentLine, MatchMethod
from ..schema import Transaction


@dataclass(frozen=True)
class Link:
    txn_id: str
    file_name: str
    page: int | None
    method: MatchMethod
    detail: str


@dataclass
class Ambiguous:
    """Code가 확정하지 못한 연결. line이 None이면 문서 전체가 대상."""

    file_name: str
    line: DocumentLine | None
    candidates: list[str]
    reason: str
    checkable: bool = True  # 에이전트가 고른 답을 Code가 검증할 단서(금액 + 날짜·기간, 또는 유일한 금액)가 있는가


@dataclass
class CodeLinks:
    links: list[Link] = field(default_factory=list)
    ambiguous: list[Ambiguous] = field(default_factory=list)


DATE_WINDOW_DAYS = 14  # 기본값. 실제 값은 matching.yaml의 date_window_days


# ── 값 비교 ──────────────────────────────────────────────────────────
def same_party(a: str | None, b: str | None) -> bool:
    x, y = normalize_match_text(a or ""), normalize_match_text(b or "")
    return len(x) >= 2 and len(y) >= 2 and (x in y or y in x)


def _dated(t: Transaction, d: date | None) -> bool:
    return d is None or d in (t.date, t.ship_date)


def _in_period(t: Transaction, line: DocumentLine) -> bool:
    return line.period_from <= t.date <= line.period_to  # type: ignore[operator]


def _narrow(pool: list[Transaction], line: DocumentLine, window: int) -> tuple[list[Transaction], list[str]]:
    """수량·품목·날짜(허용 범위)로 후보를 좁힌다. 맞는 후보가 있는 값만 쓴다. → (좁힌 후보, 일치한 값)"""
    matched: list[str] = []
    if line.quantity:
        same = [t for t in pool if t.quantity == line.quantity]
        if same:
            pool, matched = same, matched + [f"수량 {line.quantity:,}"]
    if line.description and len(pool) > 1:
        desc = normalize_match_text(line.description)
        same = [t for t in pool if t.item_name and normalize_match_text(t.item_name) in desc]
        if same:
            pool, matched = same, matched + ["품목"]
    if line.date:
        exact = [t for t in pool if _dated(t, line.date)]
        near = [t for t in pool if 0 <= (line.date - t.date).days <= window]  # 증빙 날짜는 거래일 이후에 온다
        if exact:
            pool, matched = exact, matched + [f"날짜 {line.date}"]
        elif near:
            pool, matched = near, matched + [f"날짜 {line.date} (거래일 후 {window}일 안)"]
    return pool, matched


def _match_line(line: DocumentLine, cands: list[Transaction],
                window: int = DATE_WINDOW_DAYS) -> tuple[list[Transaction] | None, str]:
    """한 줄을 후보 거래와 맞춘다. → (확정 거래 또는 None, 근거/사유)."""
    if line.is_period:
        inside = [t for t in cands if _in_period(t, line)]
        if line.amount is not None and inside and sum(t.amount for t in inside) == line.amount:
            return inside, f"{line.period_from}~{line.period_to} 거래 {len(inside)}건 합계 = {line.amount:,}"
        return None, "기간 합계가 원장과 바로 맞지 않음"
    if not line.amount:
        if line.amount is None:  # 금액은 없어도 수량·품목·날짜로 후보가 하나로 좁혀지면 잇는다 (선적·인수 문서 등)
            pool, matched = _narrow(cands, line, window)
            if len(pool) == 1 and matched:
                return pool, " · ".join(matched) + " 일치 (금액 없음)"
        return None, "금액이 없는 줄 (기록 없음 확인 등) — 어떤 거래와 관련된 줄인지 판단 필요"
    same = [t for t in cands if t.amount == line.amount]
    extra: list[str] = []
    if len(same) > 1:
        same, extra = _narrow(same, line, window)
    if len(same) == 1:
        return same, " · ".join([f"금액 {line.amount:,}", *extra]) + " 일치"
    return None, "금액이 같은 거래가 없음" if not same else f"금액이 같은 거래 {len(same)}건"


def checkable(line: DocumentLine | None, cands: list[Transaction]) -> bool:
    """고른 답을 검증할 수 있는가. 금액이 있고, 날짜·기간이 있거나 같은 금액의 후보가 둘 이상이 아니어야 한다.
    검증할 수 없는 항목은 에이전트에게 고르게 하지 않는다 (같은 금액 중 아무거나 골라도 통과하므로)."""
    if line is None or not line.amount:
        return False
    if line.is_period or line.date:
        return True
    return sum(t.amount == line.amount for t in cands) <= 1


def _link_lines(doc: DocumentFacts, cands: list[Transaction], method: MatchMethod, prefix: str,
                out: CodeLinks, window: int = DATE_WINDOW_DAYS) -> int:
    """줄마다 후보와 맞춘다. 확정한 줄 수를 돌려준다 (못 정한 줄은 out.ambiguous로)."""
    hits = 0
    for line in doc.lines:
        if line.kind == "other":
            continue  # 잔액·충당금·이자처럼 거래 금액이 아닌 숫자는 연결에 쓰지 않는다 (2번이 판단 근거로 읽는다)
        if not line.amount and not line.counterparty and not line.date:
            continue  # 금액·거래처·날짜가 모두 없는 줄은 어떤 거래인지 가릴 단서가 없다
        line_cands = [t for t in cands if same_party(line.counterparty, t.counterparty_name)] \
            if line.counterparty else cands
        if line.counterparty and not line_cands:
            line_cands = cands  # 줄의 이름이 원장 거래처가 아니면(자사 이름 등) 문서의 거래처 후보로 본다
        hit, why = _match_line(line, line_cands, window)
        if hit:
            hits += 1
            line_method: MatchMethod = "period_sum" if line.is_period else method
            out.links += [Link(t.txn_id, doc.file_name, None, line_method, f"{prefix}{why}") for t in hit]
        elif line_cands:
            out.ambiguous.append(Ambiguous(doc.file_name, line, [t.txn_id for t in line_cands], why,
                                           checkable(line, line_cands)))
    return hits


def _party_candidates(doc: DocumentFacts, scope: list[Transaction]) -> list[Transaction]:
    """문서·줄에 적힌 거래처, 또는 Code가 원문·파일명에서 찾은 원장 거래처와 같은 거래처의 거래."""
    names = list(doc.counterparties) + [ln.counterparty for ln in doc.lines if ln.counterparty]
    names += doc.ledger_parties
    return [t for t in scope if any(same_party(n, t.counterparty_name) for n in names)]


def link_by_code(txns: list[Transaction], facts: dict[str, DocumentFacts],
                 window: int = DATE_WINDOW_DAYS) -> CodeLinks:
    out = CodeLinks()
    by_id = {t.txn_id: t for t in txns}
    scope = txns
    scope_ids = set(by_id)
    for doc in facts.values():
        if doc.read_error or doc.kind == "policy" or not scope:
            continue
        ids = [i for i in doc.txn_ids if i in scope_ids]
        if doc.txn_ids:
            # 전표번호가 적힌 거래는 전표번호로만 잇는다 (다른 계약번호가 함께 적혀 있어도).
            # 전표번호 없이 금액만 적힌 줄(lines)은 거래처·금액으로 따로 잇는다.
            out.links += [Link(i, doc.file_name, None, "txn_id", "원문에 전표번호") for i in ids]
            id_txns = [by_id[i] for i in doc.txn_ids if i in by_id]
            # 전표번호로 이미 이은 거래와 금액(·거래처)이 같은 줄은 그 거래의 줄이다 → 줄 단위로 다시 잇지 않는다
            extra = [ln for ln in doc.lines if ln.kind != "other" and not any(
                t.amount == ln.amount and (not ln.counterparty or same_party(ln.counterparty, t.counterparty_name))
                for t in id_txns)]
            if extra:
                rest = [t for t in scope if t.txn_id not in set(ids)]
                id_less = doc.model_copy(update={"lines": extra})
                _link_lines(id_less, _party_candidates(id_less, rest), "counterparty_amount_date",
                            "거래처 + ", out, window)
            continue
        # 계약서는 자기 문서번호가 곧 계약번호다
        keys = set(doc.contract_nos) | ({doc.document_no} if doc.kind == "contract" and doc.document_no else set())
        by_contract = [t for t in scope if t.contract_no and t.contract_no in keys]
        if by_contract:
            amount_lines = [ln for ln in doc.lines if ln.amount and ln.kind != "other"]  # 기타 숫자는 금액 비교에 쓰지 않는다
            trial = CodeLinks()
            if doc.kind != "contract" and amount_lines:
                _link_lines(doc.model_copy(update={"lines": amount_lines}), by_contract, "contract_no",
                            "계약번호 + ", trial, window)
            amounts = {t.amount for t in by_contract}
            # 계약서는 금액 줄(계약금액 등)이 있어도 계약 단위로 잇는다. 증빙은 금액이 맞는 거래로 좁힌다
            if doc.kind != "contract" and (trial.links or any(ln.amount in amounts for ln in amount_lines)):
                out.links += trial.links  # 같은 금액이 여럿이면 에이전트 판단으로
                out.ambiguous += trial.ambiguous
            else:  # 계약서이거나, 적힌 금액이 어느 거래금액과도 다르면(원가·재고 등) 계약 단위로 잇는다
                why = "문서 계약번호" if doc.kind == "contract" or not amount_lines else \
                    "문서 계약번호 (적힌 금액은 거래금액과 다름)"
                out.links += [Link(t.txn_id, doc.file_name, None, "contract_no", f"{why} {t.contract_no}")
                              for t in by_contract]
            continue
        cands = _party_candidates(doc, scope)
        if not cands:
            continue
        if doc.kind == "contract" and doc.term_from and doc.term_to:
            inside = [t for t in cands if doc.term_from <= t.date <= doc.term_to]
            if inside:  # 계약번호가 없는 계약서: 그 거래처의 계약 기간 안 거래 전부가 적용 대상
                out.links += [Link(t.txn_id, doc.file_name, None, "contract_term",
                                   f"계약 기간 {doc.term_from}~{doc.term_to} 안의 거래") for t in inside]
                continue
        tx_lines = [ln for ln in doc.lines if ln.kind != "other"]
        if tx_lines:
            _link_lines(doc.model_copy(update={"lines": tx_lines}), cands, "counterparty_amount_date", "거래처 + ", out,
                        window)
        elif len(cands) == 1:  # 줄이 없거나 기타 숫자(잔액·충당금 등)뿐이면 문서 단위로
            out.links.append(Link(cands[0].txn_id, doc.file_name, None, "counterparty_amount_date",
                                  "거래처의 유일한 거래"))
        else:
            out.ambiguous.append(Ambiguous(doc.file_name, None, [t.txn_id for t in cands],
                                           "거래처는 맞지만 어느 거래인지 문서에 구분 정보가 없음", False))
    return out
