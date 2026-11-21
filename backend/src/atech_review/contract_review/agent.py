"""묶음 판단 모드 (`review_mode: agent`): 에이전트가 묶음 원문 전체로 판단하고, 코드가 한 번에 실행·검증한다.

    프롬프트: 역할·작업 → 계약서 원문 → 증빙 원문 → 회계정책 원문 → 묶음 거래 목록 → 문서 목록
    답 하나: 판정 전부. 판정마다 근거 인용, 오류 의심이면 수정 금액식, "원장에 없음"이면 원장 확인 조건.

코드는 금액식을 실행하고(입력 값은 원장·원문·앞 단계 결과에 있어야 함), 원장 확인 조건을 원장 전체에서 실행하고,
인용이 원문에 있는지, 거래가 묶음 안인지, 모든 거래를 검토했는지 본다. 실패한 판정만 이유를 붙여 한 번 다시 묻는다.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from llm_runtime import ask_json

from ..config import load_yaml
from ..contract_review_schema import (
    ASSERTION_LABELS,
    Adjustment,
    BundleReview,
    CalcInput,
    Finding,
    Quote,
    Step,
)
from ..document_reader import read_pdf
from ..matching.documents import Ask, has_date
from ..matching.resolve import QUERY_SCHEMA, search_ledger, search_result
from ..matching_schema import DocumentRef, MatchingResult
from ..schema import Transaction
from .calc import _month_aligned, _months, ratio, won
from .checks import ReviewUnit
from .reading import find_quote, has_rate, has_value, quote_fragments

_NS, _NI = {"type": ["string", "null"]}, {"type": ["integer", "null"]}
OPS = ["sum_transactions", "multiply", "divide", "subtract", "prorate", "source_value", "check_greater"]
_STEP = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "op": {"type": "string", "enum": OPS},
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "factors": {"type": "array", "items": {"type": "string"}},  # 숫자 또는 "#k" (k번째 단계 결과)
        "a": _NS, "b": _NS, "amount": _NS, "period_from": _NS, "period_to": _NS,
    },
    "required": ["op", "txn_ids", "factors", "a", "b", "amount", "period_from", "period_to"],
}
# 수정 금액의 계산 종류. 에이전트는 종류와 값만 고르고, 식은 코드가 정한다 (calc_steps)
CALC_TYPES = ["full", "prorate", "incentive", "rate_of", "amount_diff", "source_amount", "none"]
_CALC = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "type": {"type": "string", "enum": CALC_TYPES},
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "period_from": _NS, "period_to": _NS,  # prorate: 대가의 전체 기간
        "threshold": _NS, "rate": _NS,  # incentive·rate_of: 기준 금액, 율(소수)
        "base": {"anyOf": [{"type": "string", "enum": ["total", "excess"]}, {"type": "null"}]},  # incentive
        "evidence_amount": _NS,  # amount_diff: 증빙에 적힌 그 거래의 금액
        "source_amount": _NS,  # source_amount: 원문에 적힌 금액
    },
    "required": ["type", "txn_ids", "period_from", "period_to", "threshold", "rate", "base", "evidence_amount",
                 "source_amount"],
}
_FINDING = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "assertion": {"type": "string", "enum": list(ASSERTION_LABELS)},
        "status": {"type": "string", "enum": ["issue", "insufficient", "judgment"]},
        "summary": {"type": "string"},
        "expected": _NS, "recorded": _NS,  # 오류 의심: 기준상 처리 / 회사가 한 처리
        "main_entry": _NS,  # 오류 의심: 바로잡는 주 분개 (차변 계정 / 대변 계정). amount는 이 분개의 금액
        "decisive_fact": _NS,  # 자료 부족: 무엇이 확인되면 결론이 정해지는지
        "judgment_point": _NS,  # 판단 필요: 어떤 해석이면 적정, 어떤 해석이면 오류인지
        "quotes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"file": {"type": "string"}, "page": _NI, "text": {"type": "string"}},
            "required": ["file", "page", "text"]}},
        "calc": _CALC,  # 주 분개 금액: 계산 종류와 값 (계산은 코드)
        "ledger_check": {"anyOf": [QUERY_SCHEMA, {"type": "null"}]},
        "missing_item": _NS,
    },
    "required": ["txn_ids", "assertion", "status", "summary", "expected", "recorded", "main_entry", "decisive_fact",
                 "judgment_point",
                 "quotes", "calc", "ledger_check", "missing_item"],
}
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "need_documents": {"type": "array", "items": {"type": "string"}},
        "reviewed_txn_ids": {"type": "array", "items": {"type": "string"}},
        "findings": {"type": "array", "items": _FINDING},
    },
    "required": ["need_documents", "reviewed_txn_ids", "findings"],
}


@dataclass
class Calc:
    """금액식 한 단계의 실행 결과."""

    formula: str
    result: int
    inputs: list[CalcInput]
    steps: list[Step]
    op: str = ""


@dataclass
class Session:
    """묶음 하나의 검증 상태: 보여 준 문서, 묶음 거래."""

    unit: ReviewUnit
    ledger: list[Transaction]
    closing: date
    pages: dict[str, dict[int, str]]  # 보여 준 문서의 원문
    seen: dict[str, Transaction] = field(default_factory=dict)  # 계산에 쓸 수 있는 거래 (묶음 거래)
    row_check: bool = False  # 발생 오류에 그 거래의 증빙 행을 찾아 돌려준다
    rows_shown: set[str] = field(default_factory=set)  # 이미 행을 돌려준 거래 (한 번만)

    def text(self) -> str:
        return "\n".join(t for p in self.pages.values() for t in p.values())

    def source(self, value: float, earlier: list[Calc]) -> str | None:
        """계산 입력 값의 출처: 원장 거래의 금액·수량·단가, 앞 단계 결과, 보여 준 원문. 없으면 None."""
        if float(value).is_integer():
            v = int(value)
            for t in self.seen.values():
                if v in (t.amount, t.quantity, t.unit_price):
                    return f"원장 {t.txn_id}"
            if any(v == c.result for c in earlier):
                return "앞 단계 결과"
            return "원문" if has_value(self.text(), v) else None
        return "원문" if has_rate(self.text(), float(value)) else None


# ── 금액식 실행 (코드) ────────────────────────────────────────────────
class PremiseFailed(ValueError):
    """비교 단계가 거짓: 그 판정이 말하는 오류가 성립하지 않는다 (다시 묻고, 끝까지 유지하면 회계사 확인)."""

def _num(raw: Any, earlier: list[Calc]) -> float:
    """숫자 또는 "#k" (k번째 단계 결과)."""
    text = str(raw).strip().replace(",", "")
    if text.startswith("#"):
        k = int(text[1:])
        if not 1 <= k <= len(earlier):
            raise ValueError(f"{raw}: 앞 단계가 없음")
        return earlier[k - 1].result
    try:
        return float(Decimal(text))
    except InvalidOperation as exc:
        raise ValueError(f"{raw}: 숫자가 아님") from exc


def run_step(s: Session, c: dict[str, Any], earlier: list[Calc]) -> Calc:
    """금액식 한 단계. 입력 값의 출처가 없거나 형식이 틀리면 ValueError (이유는 에이전트에게 돌려준다)."""
    c = {k: c.get(k) for k in _STEP["required"]}
    op = c["op"]
    inputs: list[CalcInput] = []

    def need(name: str, raw: Any) -> float:
        if raw is None or raw == "":
            raise ValueError(f"{op}: {name} 값이 필요함")
        value = _num(raw, earlier)
        src = "앞 단계 결과" if str(raw).strip().startswith("#") else s.source(value, earlier)
        if src is None:
            raise ValueError(f"{op}: {name}={raw}의 출처가 원장·원문·앞 단계 결과에 없음")
        inputs.append(CalcInput(name=name, value=value, source=src))
        return value

    if op == "sum_transactions":
        ids = list(dict.fromkeys(c["txn_ids"] or []))
        unknown = [i for i in ids if i not in s.seen]
        if not ids or unknown:
            raise ValueError(f"sum_transactions: 이 묶음의 거래가 아님 {unknown or '(없음)'}")
        result = sum(s.seen[i].amount for i in ids)
        inputs = [CalcInput(name="원장 금액", value=s.seen[i].amount, source=f"원장 {i}") for i in ids]
        return Calc(" + ".join(f"{s.seen[i].amount:,}" for i in ids), result, inputs,
                    [Step(name="거래 합계", operation="sum_transactions", result=result, txn_ids=ids)])
    if op == "multiply":
        factors = [need(f"인수{k}", f) for k, f in enumerate(c["factors"] or [], start=1)]
        if len(factors) < 2:
            raise ValueError("multiply: 인수가 둘 이상 필요함")
        value = Decimal(1)
        for f in factors:
            value *= Decimal(str(f))
        result = won(value)
        return Calc(" × ".join(f"{f:,.0f}" if float(f).is_integer() else f"{f:g}" for f in factors), result,
                    inputs, [Step(name="곱", operation="multiply", inputs={"factors": [f"{f:g}" for f in factors]},
                                  result=result)])
    if op == "divide":
        a, b = need("a", c["a"]), need("b", c["b"])
        if not b:
            raise ValueError("divide: 0으로 나눌 수 없음")
        return Calc(f"{a:,.0f} ÷ {b:g}", won(Decimal(str(a)) / Decimal(str(b))), inputs, [])
    if op == "subtract":
        a, b = need("a", c["a"]), need("b", c["b"])
        return Calc(f"{a:,.0f} − {b:,.0f}", won(Decimal(str(a)) - Decimal(str(b))), inputs, [])
    if op == "source_value":
        result = won(Decimal(str(need("a", c["a"]))))
        return Calc(f"원문 금액 {result:,}", result, inputs, [])
    if op == "check_greater":  # a > b 여야 오류가 성립 (예: 실적 합계 > 장려금 기준)
        a, b = need("a", c["a"]), need("b", c["b"])
        if not a > b:
            raise PremiseFailed(f"check_greater: {a:,.0f} > {b:,.0f}가 아님 — 이 판정의 전제가 성립하지 않음")
        return Calc(f"{a:,.0f} > {b:,.0f}", int(a), inputs, [])
    if op == "prorate":
        amount = int(need("amount", c["amount"] if c["amount"] not in (None, "") else c["a"]))  # a에 적어도 받는다
        try:
            start, end = date.fromisoformat(c["period_from"] or ""), date.fromisoformat(c["period_to"] or "")
        except ValueError as exc:
            raise ValueError("prorate: period_from·period_to는 YYYY-MM-DD") from exc
        text = s.text()
        for name, day in (("period_from", start), ("period_to", end)):
            if not has_date(text, day):
                raise ValueError(f"prorate: {name} {day}이 원문에 없음")
            inputs.append(CalcInput(name=name, value=day.isoformat(), source="원문"))
        if end < start:
            raise ValueError("prorate: 기간 끝이 시작보다 앞섬")
        after = max(start, s.closing + timedelta(days=1))
        if after > end:
            n, m, unit = 0, 1, "일"
        elif _month_aligned(start, end) and _month_aligned(after, end):
            n, m, unit = _months(after, end), _months(start, end), "개월"
        else:
            n, m, unit = (end - after).days + 1, (end - start).days + 1, "일"
        result = won(Decimal(amount) * n / m)
        return Calc(f"{amount:,} × 결산일 후 {n}{unit} ÷ 전체 {m}{unit}", result, inputs,
                    [Step(name="기간 안분", operation="multiply", inputs={"factors": [str(amount), ratio(n, m)]},
                          result=result)])
    raise ValueError(f"모르는 계산 {op}")


def run_amount(s: Session, steps: list[dict[str, Any]]) -> list[Calc]:
    """금액식 전체. 마지막 단계(비교 제외)의 결과가 수정 금액이다."""
    done: list[Calc] = []
    for k, c in enumerate(steps, start=1):
        try:
            calc = run_step(s, c, done)
            calc.op = c.get("op") or ""
            done.append(calc)
        except PremiseFailed as exc:
            raise PremiseFailed(f"금액식 {k}단계: {exc}") from exc
        except (ValueError, ArithmeticError, TypeError) as exc:
            raise ValueError(f"금액식 {k}단계: {exc}") from exc
    return done


def _step(op: str, **kw: Any) -> dict[str, Any]:
    return {"op": op, "txn_ids": [], "factors": [], "a": None, "b": None, "amount": None,
            "period_from": None, "period_to": None} | kw


def calc_steps(c: dict[str, Any], order: tuple[str, str] = ("#1", "#2")) -> list[dict[str, Any]]:
    """계산 종류 → 금액식 단계. 값의 출처 확인과 실행은 run_amount가 한다."""
    kind, ids = c.get("type"), list(c.get("txn_ids") or [])
    total = _step("sum_transactions", txn_ids=ids)
    if kind == "full":  # 거래 금액 전체를 취소·이연·재분류
        return [total]
    if kind == "prorate":  # 거래 금액 × 결산일 후 기간 ÷ 전체 기간
        return [total, _step("prorate", amount="#1", period_from=c.get("period_from"), period_to=c.get("period_to"))]
    if kind == "incentive":  # 거래 합계가 기준을 넘으면 (전체 또는 초과분) × 율
        head = [total, _step("check_greater", a="#1", b=c.get("threshold"))]
        if c.get("base") == "excess":
            return [*head, _step("subtract", a="#1", b=c.get("threshold")), _step("multiply", factors=["#3", c.get("rate")])]
        return [*head, _step("multiply", factors=["#1", c.get("rate")])]
    if kind == "rate_of":  # 거래 합계 × 율
        return [total, _step("multiply", factors=["#1", c.get("rate")])]
    if kind == "amount_diff":  # 원장 금액과 증빙 금액의 차이 (큰 쪽 − 작은 쪽)
        return [total, _step("source_value", a=c.get("evidence_amount")), _step("subtract", a=order[0], b=order[1])]
    if kind == "source_amount":  # 원문에 적힌 금액 (원장에 없는 의무·추정액)
        return [_step("source_value", a=c.get("source_amount"))]
    if kind == "none":
        raise ValueError("계산 종류 none: 정해진 계산으로 금액을 정할 수 없음")
    raise ValueError(f"모르는 계산 종류 {kind}")


def run_calc(s: Session, c: dict[str, Any] | None) -> list[Calc]:
    """계산 종류와 값으로 수정 금액을 계산한다 (코드가 정한 식)."""
    if not c:
        raise ValueError("calc(계산 종류와 값)가 없음")
    if c.get("type") == "amount_diff":  # 어느 쪽이 큰지는 계산해 봐야 안다
        first = run_amount(s, calc_steps(c)[:2])
        return run_amount(s, calc_steps(c, ("#1", "#2") if first[0].result >= first[1].result else ("#2", "#1")))
    return run_amount(s, calc_steps(c))


# ── 프롬프트 ─────────────────────────────────────────────────────────
def _doc_text(pages: dict[int, str], limit: int) -> str:
    body = "\n".join(f"[page {p}]\n{t}" for p, t in sorted(pages.items()))
    return body if len(body) <= limit else body[:limit] + "\n…(이하 생략)"


def document_list(matching: MatchingResult) -> list[dict[str, Any]]:
    """입력 폴더의 모든 문서 (1번 해석 요약). 1번에서 어느 거래에도 안 이어진 문서는 표시한다."""
    refs: dict[str, tuple[DocumentRef, str]] = {}
    for b in matching.bundles:
        for d in [*b.contract_documents, *b.evidence_documents]:
            refs.setdefault(d.file_name, (d, f"계약 {b.contract_no}"))
    for m in matching.unbundled:
        for d in m.documents:
            refs.setdefault(d.file_name, (d, "증빙만 있는 거래"))
    for d in matching.common_documents:
        refs.setdefault(d.file_name, (d, "회계정책 (모든 묶음)"))
    for d in matching.unlinked_documents:
        refs.setdefault(d.file_name, (d, "어느 거래에도 안 이어짐"))
    return [{k: v for k, v in {"file": f, "role": d.role, "title": d.title, "document_no": d.document_no,
                               "linked_to": where}.items() if v} for f, (d, where) in sorted(refs.items())]


def _txn_row(t: Transaction) -> dict[str, Any]:
    row = {"txn_id": t.txn_id, "ledger": t.ledger, "date": t.date.isoformat(), "counterparty": t.counterparty_name,
           "amount": t.amount, "quantity": t.quantity, "unit_price": t.unit_price, "item": t.item_name,
           "account": t.account_name, "contract_no": t.contract_no, "memo": t.memo,
           "ship_date": t.ship_date and t.ship_date.isoformat()}
    return {k: v for k, v in row.items() if v is not None}


def bundle_prompt(s: Session, policy: list[str], policy_inline: bool, docs: list[dict[str, Any]], limit: int) -> str:
    u = s.unit
    contract = "\n\n".join(f"### {f}\n{_doc_text(s.pages[f], limit)}" for f in u.contract_files) or "계약서 없음"
    evidence = "\n\n".join(f"### {f}\n{_doc_text(s.pages[f], limit)}" for f in u.evidence_files) or "증빙 없음"
    if not policy:
        pol = "회사 회계정책 문서 없음"
    elif policy_inline:
        pol = "\n\n".join(f"### {f}\n{_doc_text(s.pages[f], limit)}" for f in policy)
    else:
        pol = "길어서 목록만: " + ", ".join(policy) + " (need_documents로 요청)"
    return "\n\n".join([
        f"[결산일] {s.closing.isoformat()}",
        f"[검토 단위] {u.review_id} / 거래처 {', '.join(u.counterparty_names)}",
        "[계약서 원문]\n" + contract,
        "[증빙 원문]\n" + evidence,
        "[회사 회계정책]\n" + pol,
        "[이 묶음의 모든 거래]\n" + json.dumps([_txn_row(t) for t in u.txns], ensure_ascii=False),
        "[입력 폴더의 문서 목록 (필요하면 need_documents로 원문 요청)]\n" + json.dumps(docs, ensure_ascii=False),
    ])


# ── 답 검증 (코드) ────────────────────────────────────────────────────
def _amounts_in_evidence(s: Session, ids: list[str], vat_rate: float = 0.1) -> str | None:
    """정확성 오류의 반증: 거래마다 원장 금액(또는 부가세 포함액)이 그 거래에 1번이 이은 증빙 원문에 있으면,
    증빙과 원장이 다르다는 판정은 원문과 맞지 않는다. 모든 거래가 그렇다면 → 설명, 아니면 None."""
    shown = []
    for i in ids:
        files = [d.file_name for d in s.unit.matches[i].documents if d.role == "evidence" and d.file_name in s.pages]
        txn = s.seen[i]
        text = "\n".join(v for f in files for v in s.pages[f].values())
        if not files or not any(has_value(text, v) for v in (txn.amount, round(txn.amount * (1 + vat_rate)))):
            return None
        shown.append(f"{i} {txn.amount:,}")
    return ", ".join(shown)


ROW_NOTE = "행 확인:"  # 발생 오류에 행을 돌려준 기록 (warnings에 남겨 효과를 센다)


def _amounts(t: Transaction, vat_rate: float = 0.1) -> tuple[int, int]:
    return t.amount, round(t.amount * (1 + vat_rate))


def find_row(t: Transaction, pages: dict[int, str], before: int = 5, after: int = 6) -> tuple[int, str] | None:
    """증빙에서 그 거래의 행: 원장 금액(또는 부가세 포함액)이 적힌 줄과 앞뒤 몇 줄.
    후보가 여럿이면 전표번호·거래일·거래처명이 함께 적힌 것을 고른다. → (쪽, 행 원문) 또는 None."""
    best: tuple[int, int, str] | None = None
    for page, text in sorted(pages.items()):
        lines = text.splitlines()
        for k, line in enumerate(lines):
            if not any(has_value(line, v) for v in _amounts(t)):
                continue
            row = "\n".join(lines[max(0, k - before): k + after])
            score = (t.txn_id in row) * 4 + has_date(row, t.date) * 2 + bool(
                t.counterparty_name and t.counterparty_name in row)
            if best is None or score > best[0]:
                best = (score, page, row)
    return (best[1], best[2]) if best else None


def _own_rows(s: Session, ids: list[str], width: int = 300) -> str | None:
    """발생 오류의 확인: 거래마다 1번이 이은 증빙에서 그 거래의 행(금액 기준)을 찾는다.
    찾은 행(아직 돌려주지 않은 것)을 → 설명, 없으면 None. 판정은 버리지 않고 행을 보여 주고 다시 묻는다."""
    found = []
    for i in ids:
        if i in s.rows_shown:
            continue
        for f in (d.file_name for d in s.unit.matches[i].documents if d.role == "evidence" and d.file_name in s.pages):
            if hit := find_row(s.seen[i], s.pages[f]):
                found.append(f"{i}: {f} {hit[0]}쪽 「{' '.join(hit[1].split())[:width]}」")
                s.rows_shown.add(i)
                break
    return "; ".join(found) or None


def _quotes(s: Session, raw: list[dict[str, Any]]) -> list[Quote]:
    out = []
    for q in raw:
        pages = s.pages.get(q["file"])
        if not pages:
            continue
        page = find_quote(q["text"], pages, q["page"])
        if page is None and (frag := quote_fragments(q["text"], pages, q["page"])):
            page = frag[0]
        if page is not None:
            out.append(Quote(file_name=q["file"], page=page, text=q["text"]))
    return out


def amount_of(calcs: list[Calc]) -> int | None:
    """수정 금액: 비교가 아닌 마지막 단계의 결과 (0이면 고칠 것이 없다)."""
    money = [c for c in calcs if c.op != "check_greater"]
    return money[-1].result if money and money[-1].result else None


UNRECORDED = {"completeness", "valuation"}  # "원장에 없음"이 판정의 전제인 주장


def _summary(item: dict[str, Any], status: str) -> str:
    text = item.get("summary") or "-"
    if status == "issue" and item.get("expected") and item.get("recorded"):
        entry = f" / 수정 분개: {item['main_entry'].strip()}" if (item.get("main_entry") or "").strip() else ""
        return f"{text} (기준: {item['expected'].strip()} / 회사 처리: {item['recorded'].strip()}{entry})"
    if status == "insufficient" and (fact := (item.get("decisive_fact") or "").strip()):
        return f"{text} (확인할 사실: {fact})"
    if status == "judgment" and (point := (item.get("judgment_point") or "").strip()):
        return f"{text} (판단할 점: {point})"
    return text


@dataclass
class Checked:
    finding: Finding
    calcs: list[Calc]  # 수정 금액식 (오류 의심만)
    amount_error: str | None = None  # 끝까지 코드 검증을 통과하지 못한 이유 (회계사 확인, 금액 미확정)


def check_answer(s: Session, raw: dict[str, Any], last: bool,
                 show_rows: int = 20) -> tuple[list[Checked], list[str], list[str]]:
    """답 전체를 코드로 확인한다. → (통과한 판정, 다시 물을 이유, 버린 판정 기록).

    마지막 시도(last)에서는 다시 묻지 않는다: 인용이 없거나 묶음 밖인 판정은 버리고,
    코드 검증(원장 확인·증빙 행·금액식·전제)을 끝까지 통과하지 못한 오류 의심은 회계사 확인(검토 필요)으로 둔다.
    """
    unit_ids = {t.txn_id for t in s.unit.txns}
    out: list[Checked] = []
    errors: list[str] = []
    missing = sorted(unit_ids - set(raw.get("reviewed_txn_ids") or []))
    if missing:
        errors.append(f"reviewed_txn_ids에 빠진 거래: {missing[:10]} (묶음의 모든 거래를 검토해야 함)")
    for n, item in enumerate(raw.get("findings") or [], start=1):
        ids = list(dict.fromkeys(item.get("txn_ids") or []))
        if not ids or not set(ids) <= unit_ids:
            errors.append(f"판정 {n}: 거래 {sorted(set(ids) - unit_ids) or '없음'}은 이 묶음에 없음")
            continue
        quotes = _quotes(s, item.get("quotes") or [])
        if not quotes:
            errors.append(f"판정 {n}: 원문에서 찾은 근거 인용이 없음 (원문 구절을 그대로 옮길 것)")
            continue
        status, need = item["status"], (item.get("missing_item") or "").strip()
        calcs: list[Calc] = []
        amount_error = None
        if status == "issue":
            problem = None
            expected, recorded = (item.get("expected") or "").strip(), (item.get("recorded") or "").strip()
            if not expected or not recorded:
                problem = "오류 의심에는 expected(기준상 처리)와 recorded(회사가 한 처리)가 필요함"
            elif not (item.get("main_entry") or "").strip():
                problem = ("오류 의심에는 main_entry(바로잡는 주 분개: 차변 계정 / 대변 계정)가 필요함. "
                           "바로잡을 분개가 없으면 오류가 아니므로 findings에서 뺄 것")
            elif item["assertion"] in UNRECORDED and not item.get("ledger_check"):
                problem = "원장에 없다는 판정(완전성·평가)에는 ledger_check(이미 있다면 맞을 원장 조건)가 필요함"
            elif item["assertion"] == "occurrence" and s.row_check and (rows := _own_rows(s, ids)):
                problem = f"이 거래의 증빙 행이 원문에 있음. 그 행을 다시 읽고 판단할 것 → {rows}"
            elif item["assertion"] == "accuracy" and (found := _amounts_in_evidence(s, ids)):
                problem = f"원장 금액이 그 거래에 이어진 증빙 원문에 있음 ({found})"
            elif (query := item.get("ledger_check")) and (hits := search_ledger(query, s.ledger)):
                shown = json.dumps(search_result(hits, show_rows), ensure_ascii=False)[:600]
                problem = f"원장 확인 조건에 맞는 거래가 있음 → {shown}"
            if problem and not last:
                errors.append(f"판정 {n}: {problem}")
                continue
            if problem:
                amount_error = problem
            elif (item.get("calc") or {}).get("type") == "none":  # 정해진 계산 종류가 없다고 답함: 회계사가 금액을 정함
                amount_error = "정해진 계산 종류로 금액을 정할 수 없다고 답함"
            else:
                try:
                    calcs = run_calc(s, item.get("calc"))
                    amount = amount_of(calcs)
                    if not amount:
                        raise ValueError("계산 결과가 0")
                    total = sum(s.seen[i].amount for i in ids)
                    # 원장에 없는 금액(완전성)이 아니면 수정 금액은 판정한 거래 금액 안이다
                    if item["assertion"] != "completeness" and abs(amount) > total:
                        raise ValueError(f"수정 금액 {amount:,}이 판정한 거래 금액 합계 {total:,}보다 큼 (계산 종류·값을 확인할 것)")
                except ValueError as exc:  # 전제 거짓(PremiseFailed) 포함
                    if not last:
                        errors.append(f"판정 {n}: {exc}")
                        continue
                    amount_error = f"계산: {exc}"
            if amount_error:
                # 다시 물어도 LLM이 오류를 유지했는데 코드 검증을 통과하지 못함: 어느 쪽이 맞는지 모르므로
                # 버리지 않고(통과시키지 않고) 회계사가 확인한다 (검토 필요). 근거 인용이 없는 판정은 위에서 버린다
                calcs = []
                if last:  # 기록으로 남긴다 (첫 시도의 none은 다시 물을 이유가 아님)
                    errors.append(f"판정 {n}: 코드 검증과 엇갈려 회계사 확인으로 넘김 — {amount_error}")
        if status == "insufficient" and not (item.get("decisive_fact") or "").strip():
            if not last:
                errors.append(f"판정 {n}: 자료 부족에는 decisive_fact(무엇이 확인되면 결론이 정해지는지)가 필요함. "
                              "적을 수 없으면 적정이므로 findings에서 뺄 것")
                continue
            errors.append(f"판정 {n}: decisive_fact가 없어 버림")
            continue
        if status == "insufficient" and not need:
            if not last:
                errors.append(f"판정 {n}: 자료 부족에는 missing_item이 필요함")
                continue
            need = "판단에 필요한 자료"
        point = (item.get("judgment_point") or "").strip()
        if status == "judgment" and not point:
            if not last:
                errors.append(f"판정 {n}: 판단 필요에는 judgment_point(어떤 해석이면 적정, 어떤 해석이면 오류인지)가 "
                              "필요함. 적을 수 없으면 한쪽으로 결론을 낼 것")
                continue
            errors.append(f"판정 {n}: judgment_point가 없어 버림")
            continue
        out.append(Checked(Finding(
            assertion=item["assertion"], status=status, txn_ids=ids, summary=_summary(item, status),
            decided_by="agent", evidence=quotes, documents=list(dict.fromkeys(q.file_name for q in quotes)),
            calc="tool" if status == "issue" else None, missing_item=need if status == "insufficient" else None,
            judgment_point=point if status == "judgment" else None,
            values={"amount": amount} if status == "issue" and (amount := amount_of(calcs)) else {},
        ), calcs, amount_error))
    if last:
        return out, [], errors
    return out, errors, []


def _adjustment(unit: ReviewUnit, c: Checked, n: int) -> Adjustment:
    f, calcs = c.finding, c.calcs
    if c.amount_error:  # 코드 검증과 엇갈림: 회계사가 판정과 금액을 확인한다
        return Adjustment(calc_id=f"{unit.review_id}:A{n}", review_id=unit.review_id, assertion=f.assertion,
                          calc="tool", txn_ids=f.txn_ids, status="review", formula=f"검증 엇갈림: {c.amount_error}",
                          effect=f.summary[:80])
    steps = [st for k in calcs for st in k.steps]
    if steps:
        steps[-1] = steps[-1].model_copy(update={"final": True})
    return Adjustment(
        calc_id=f"{unit.review_id}:A{n}", review_id=unit.review_id, assertion=f.assertion, calc="tool",
        txn_ids=f.txn_ids, status="done", formula=" → ".join(k.formula for k in calcs),
        inputs=[i for k in calcs for i in k.inputs], amount=amount_of(calcs), steps=steps, effect=f.summary[:80])


def review_bundle(unit: ReviewUnit, txns: list[Transaction], matching: MatchingResult, closing: date,
                  cfg: dict[str, Any], ask: Ask, pdf_pages: dict[str, dict[int, str]],
                  docs: list[dict[str, Any]] | None = None) -> tuple[list[Finding], list[Adjustment], str | None,
                                                                    list[str], float, int]:
    """묶음 하나 → (판정, 수정 금액, 사람 검토 사유, 버린 판정 기록, 비용, 호출 수)."""
    acfg = cfg["agent"]
    policy = [d.file_name for d in matching.common_documents if d.file_name in pdf_pages]
    shown = [*unit.contract_files, *unit.evidence_files, *policy]
    pages = {f: pdf_pages[f] for f in shown if f in pdf_pages}
    s = Session(unit, txns, closing, pages, seen={t.txn_id: t for t in unit.txns},
                row_check=bool(acfg["occurrence_row_check"]))
    inline = sum(len(t) for f in policy for t in pdf_pages[f].values()) <= acfg["policy_max_chars"]
    if not inline:
        for f in policy:
            s.pages.pop(f, None)
    docs = docs if docs is not None else document_list(matching)
    head = bundle_prompt(s, policy, inline, docs, cfg["max_document_chars"])
    extra: list[str] = []  # 에이전트가 요청해 붙인 문서
    usd, calls, errors, opened = 0.0, 0, [], False
    checked: list[Checked] = []
    dropped: list[str] = []
    attempts = 0
    while True:
        prompt = head
        if extra:
            prompt += "\n\n[요청한 문서 원문]\n" + "\n\n".join(
                f"### {f}\n{_doc_text(pdf_pages[f], cfg['max_document_chars'])}" for f in extra)
        if errors:
            prompt += "\n\n[이전 답이 검증에 실패한 이유 — 고쳐서 답 전체를 다시 내라]\n" + "\n".join(errors)
        try:
            raw, cost = ask(cfg["prompts"]["bundle"], prompt, ANSWER_SCHEMA, "bundle_review")
        except Exception as exc:  # noqa: BLE001 — 한 묶음이 실패해도 나머지는 계속, 실패한 묶음은 사람에게
            return [], [], f"묶음 판단 호출 실패 ({type(exc).__name__})", dropped, usd, calls
        usd, calls = usd + cost, calls + 1
        wanted = [f for f in raw.get("need_documents") or [] if f in pdf_pages and f not in s.pages]
        if wanted and not opened:  # 요청한 문서는 한 번만 붙여 다시 묻는다
            opened = True
            extra += wanted[:acfg["max_extra_documents"]]
            s.pages |= {f: pdf_pages[f] for f in extra}
            continue
        last = attempts >= acfg["answer_retries"]
        checked, errors, dropped = check_answer(s, raw, last, acfg["search_show_rows"])
        attempts += 1
        if not errors:
            break
    adjustments = [_adjustment(unit, c, n) for n, c in enumerate(checked, start=1) if c.finding.status == "issue"]
    kept = {i for c in checked if c.finding.assertion == "occurrence" and c.finding.status == "issue"
            for i in c.finding.txn_ids}
    dropped += [f"{ROW_NOTE} {i} 증빙 행을 보여 준 뒤 발생 오류 {'유지' if i in kept else '철회'}"
                for i in sorted(s.rows_shown)]
    return [c.finding for c in checked], adjustments, None, dropped, usd, calls


def run_agent_review(units: list[ReviewUnit], txns: list[Transaction], matching: MatchingResult, data_dir: Path,
                     closing: date, cfg: dict[str, Any] | None = None,
                     ask: Ask = ask_json) -> tuple[list[BundleReview], list[Adjustment], dict[str, Any]]:
    cfg = cfg or load_yaml("contract_review.yaml")
    t0 = time.perf_counter()
    names = sorted({p.name for p in data_dir.glob("*.pdf")})
    pdf_pages = {n: {p.page: p.text for p in read_pdf(data_dir / n).pages} for n in names}
    docs = document_list(matching)
    t1 = time.perf_counter()

    def one(u: ReviewUnit):
        return review_bundle(u, txns, matching, closing, cfg, ask, pdf_pages, docs)

    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        out = list(pool.map(one, units))
    t2 = time.perf_counter()
    reviews, adjustments, usd, calls, dropped = [], [], 0.0, 0, 0
    rows = {"유지": 0, "철회": 0}
    for u, (findings, adjs, human, notes, cost, n) in zip(units, out, strict=True):
        shown = [x for x in notes if x.startswith(ROW_NOTE)]
        for x in shown:
            rows["유지" if x.endswith("유지") else "철회"] += 1
        usd, calls, dropped = usd + cost, calls + n, dropped + len(notes) - len(shown)
        reviews.append(BundleReview(
            review_id=u.review_id, contract_no=u.contract_no, counterparty_names=u.counterparty_names,
            txn_ids=[t.txn_id for t in u.txns], documents=u.documents, findings=findings, needs_human=human,
            warnings=notes))
        adjustments += adjs
    stats = {"usd": usd, "calls": calls, "dropped": dropped, "occurrence_rows_shown": rows,
             "seconds": {"pdf_text": round(t1 - t0, 1), "bundle_review": round(t2 - t1, 1)}}
    return reviews, adjustments, stats
