"""2번 계약·증빙 검토: 에이전트가 묶음 원문 전체로 판단하고, 코드가 한 번에 실행·검증한다.

    프롬프트: 역할·작업 → 계약서 원문 → 증빙 원문 → 회계정책 원문 → 묶음 거래 목록 → 문서 목록
    1차 답: 판정 전부. 판정마다 근거 인용, 분개·계정, "원장에 없음"이면 원장 확인 조건 (금액 계산 없음).
    2차 답: 판정 검증을 통과한 오류 의심마다 수정 금액식만 (판정은 바꿀 수 없음).

코드는 원장 확인 조건을 원장 전체에서 실행하고, 인용이 원문에 있는지, 거래가 묶음 안인지, 모든 거래를 검토했는지 보고,
금액식을 실행한다(입력 값은 원장·원문·앞 단계 결과에 있어야 함). 판정 문제는 판정을, 계산 문제는 계산만 이유를 붙여 다시 묻는다.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from llm_runtime import BudgetExceeded, ask_json

from ..config import load_yaml
from ..contract_review_schema import (
    ASSERTION_LABELS,
    AccountBasis,
    Adjustment,
    BundleReview,
    CalcInput,
    Finding,
    JournalEntry,
    Quote,
    ReviewAttempt,
    Step,
)
from ..document_reader import read_pdf
from ..matching.documents import Ask, has_date
from ..matching.resolve import QUERY_SCHEMA, search_ledger, search_result
from ..matching_schema import DocumentRef, MatchingResult
from ..schema import Transaction
from .source_text import find_quote, has_rate, has_value, quote_fragments, source_quote, without_inserted_labels
from .unit import ReviewUnit

_NS, _NI = {"type": ["string", "null"]}, {"type": ["integer", "null"]}
OPS = ["sum_transactions", "sum_counterparty", "multiply", "divide", "subtract", "add", "allocate", "allocate_parts", "prorate",
       "source_value",
       "check_greater"]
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
ESTIMATES = ["present_value", "effective_interest", "lower_of_cost_nrv", "expected_value", "recoverable_shortfall"]
CALC_TYPES = ["full", "prorate", "incentive", "rate_of", "amount_diff", "source_amount", "steps", *ESTIMATES, "none"]
_OUTCOME = {"type": "object", "additionalProperties": False,
            "properties": {"probability": _NS, "amount": _NS}, "required": ["probability", "amount"]}
_CALC = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "type": {"type": "string", "enum": CALC_TYPES},
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "period_from": _NS, "period_to": _NS,  # prorate: 대가의 전체 기간
        "threshold": _NS, "rate": _NS,  # incentive·rate_of: 기준 금액, 율(소수). 추정: 기간당 할인율·이자율
        "base": {"anyOf": [{"type": "string", "enum": ["total", "excess"]}, {"type": "null"}]},  # incentive
        "evidence_amount": _NS,  # amount_diff: 증빙에 적힌 그 거래의 금액
        "source_amount": _NS,  # source_amount: 원문에 적힌 금액
        # 추정 측정 (회계기준의 측정 방법)
        "payment": _NS, "periods": _NS,  # present_value: 회당 지급액, 횟수 / effective_interest: 전체 기간 수
        "timing": {"anyOf": [{"type": "string", "enum": ["begin", "end"]}, {"type": "null"}]},  # 지급 시점
        "start_amount": _NS, "end_amount": _NS, "elapsed": _NS,  # effective_interest: 기초·만기 금액, 경과 기간 수
        "quantity": _NS, "unit_cost": _NS, "unit_price": _NS, "unit_selling_cost": _NS,  # lower_of_cost_nrv
        "outcomes": {"anyOf": [{"type": "array", "items": _OUTCOME}, {"type": "null"}]},  # expected_value
        "balance": _NS, "recoverable": _NS,  # recoverable_shortfall
        "booked": _NS,  # 모든 종류: 이미 기장한 금액 (수정액 = 필요한 금액 − 기장액)
        "steps": {"type": "array", "items": _STEP, "maxItems": 12},
    },
    "required": ["type", "txn_ids", "period_from", "period_to", "threshold", "rate", "base", "evidence_amount",
                 "source_amount", "payment", "periods", "timing", "start_amount", "end_amount", "elapsed",
                 "quantity", "unit_cost", "unit_price", "unit_selling_cost", "outcomes", "balance", "recoverable",
                 "booked", "steps"],
}
# 기존 측정 연산을 복합 계산에서도 사용한다. 별도 계산기나 그래프 노드를 만들지 않는다.
MEASUREMENT_FIELDS = ["payment", "rate", "periods", "timing", "start_amount", "end_amount", "elapsed",
                      "quantity", "unit_cost", "unit_price", "unit_selling_cost", "outcomes", "balance", "recoverable"]
OPS.extend(ESTIMATES)
_STEP["properties"].update({k: _CALC["properties"][k] for k in MEASUREMENT_FIELDS})
_STEP["required"].extend(k for k in MEASUREMENT_FIELDS if k not in _STEP["required"])
_ENTRY = {"type": "object", "additionalProperties": False,
          "properties": {"debit": {"type": "string"}, "credit": {"type": "string"}},
          "required": ["debit", "credit"]}
_FINDING = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "assertion": {"type": "string", "enum": list(ASSERTION_LABELS)},
        "status": {"type": "string", "enum": ["ok", "issue", "insufficient", "judgment"]},
        "condition_assessment": {"type": "string", "enum": ["fulfilled", "violated", "unknown", "not_applicable"]},
        "condition_evidence": {"type": "string", "enum": ["direct_statement", "absence_of_record", "not_applicable"]},
        "entry_scope": {"type": "string", "enum": ["entire_selected_ledger_amount", "partial", "measurement", "not_applicable"]},
        "occurrence_basis": {"type": "string", "enum": ["duplicate_underlying_event", "contradictory_performance", "missing_performance_fact", "not_applicable"]},
        "shared_event_id": _NS,
        "summary": {"type": "string"},
        "expected": _NS, "recorded": _NS,  # 오류 의심: 기준상 처리 / 회사가 한 처리
        "journal_entry": {"anyOf": [_ENTRY, {"type": "null"}]},
        "recorded_accounts": {"type": "array", "items": {"type": "string"}},
        "treatment_relation": {"type": ["string", "null"], "enum": ["same", "different", "unknown", None]},
        "decisive_fact": _NS,  # 자료 부족: 무엇이 확인되면 결론이 정해지는지
        "judgment_point": _NS,  # 판단 필요: 어떤 해석이면 적정, 어떤 해석이면 오류인지
        "quotes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"file": {"type": "string"}, "page": _NI, "text": {"type": "string"}},
            "required": ["file", "page", "text"]}},
        "calc": _CALC,  # 주 분개 금액: 계산 종류와 값 (계산은 코드)
        # 이 오류를 바로잡는 데 필요한 분개 전체 (이 판정의 분개 포함). 코드는 각 분개에 판정이 있는지만 본다
        "required_entries": {"type": "array", "items": _ENTRY},
        # 계산에 쓴 원문 값마다 그 값이 적힌 행 (코드가 행·값·대상을 확인해 출처 범위에 더한다)
        "value_sources": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"value": {"type": "string"}, "file": {"type": "string"}, "page": _NI, "text": {"type": "string"}},
            "required": ["value", "file", "page", "text"]}},
        "ledger_check": {"anyOf": [QUERY_SCHEMA, {"type": "null"}]},
        "missing_item": _NS,
    },
    "required": ["txn_ids", "assertion", "status", "summary", "expected", "recorded", "decisive_fact",
                 "judgment_point",
                 "quotes", "calc", "ledger_check", "missing_item", "condition_assessment", "condition_evidence", "entry_scope", "occurrence_basis", "shared_event_id",
                 "journal_entry", "recorded_accounts", "treatment_relation", "value_sources", "required_entries"],
}


def _finding_variant(status: str, *, unrecorded: bool = False) -> dict[str, Any]:
    """네 결론의 기존 의미를 응답 문법에도 반영한다. 정상 설명을 빈 오류 분개로 받지 않는다."""
    properties = dict(_FINDING["properties"])
    properties["status"] = {"type": "string", "enum": [status]}
    if status == "issue":
        properties["expected"] = properties["recorded"] = {"type": "string"}
        properties["journal_entry"] = _ENTRY
        properties["assertion"] = {"type": "string", "enum": ["completeness"] if unrecorded else
                                   [name for name in ASSERTION_LABELS if name != "completeness"]}
        if unrecorded:
            properties["ledger_check"] = QUERY_SCHEMA
        else:
            properties["recorded_accounts"] = {**properties["recorded_accounts"], "minItems": 1}
        for name in ("missing_item", "decisive_fact", "judgment_point"):
            properties[name] = {"type": "null"}
    else:
        for name in ("expected", "recorded", "journal_entry", "treatment_relation", "calc", "ledger_check"):
            properties[name] = {"type": "null"}
        properties["recorded_accounts"] = {**properties["recorded_accounts"], "maxItems": 0}
        properties["value_sources"] = {**properties["value_sources"], "maxItems": 0}
        properties["required_entries"] = {**properties["required_entries"], "maxItems": 0}
        properties["missing_item"] = {"type": "string" if status == "insufficient" else "null"}
        properties["decisive_fact"] = {"type": "string" if status == "insufficient" else "null"}
        properties["judgment_point"] = {"type": "string" if status == "judgment" else "null"}
    return {**_FINDING, "properties": properties}


ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "need_documents": {"type": "array", "items": {"type": "string"}},
        "reviewed_txn_ids": {"type": "array", "items": {"type": "string"}},
        "findings": {"type": "array", "items": {"anyOf": [
            _finding_variant("issue"), _finding_variant("issue", unrecorded=True),
            *(_finding_variant(status) for status in ("ok", "insufficient", "judgment"))]}},
    },
    "required": ["need_documents", "reviewed_txn_ids", "findings"],
}
# 판정과 금액 계산을 나눠 묻는다. 1차는 판정만 (금액 칸 없음), 2차는 오류 판정마다 금액 계산만 (판정은 바꿀 수 없음).
# 계산 검증이 실패하면 판정은 그대로 두고 계산만 다시 묻는다. ANSWER_SCHEMA(둘을 함께 낸 답)도 check_answer가 그대로 검증한다.
CALC_FIELDS = ("calc", "value_sources")


def _judgment_only(variant: dict[str, Any]) -> dict[str, Any]:
    properties = {k: v for k, v in variant["properties"].items() if k not in CALC_FIELDS}
    return {**variant, "properties": properties, "required": [k for k in variant["required"] if k not in CALC_FIELDS]}


JUDGE_SCHEMA: dict[str, Any] = {
    **ANSWER_SCHEMA,
    "properties": {**ANSWER_SCHEMA["properties"], "findings": {"type": "array", "items": {"anyOf": [
        _judgment_only(v) for v in ANSWER_SCHEMA["properties"]["findings"]["items"]["anyOf"]]}}},
}
CALC_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {"calcs": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"finding": {"type": "integer"}, "calc": _CALC,
                       "value_sources": _FINDING["properties"]["value_sources"]},
        "required": ["finding", "calc", "value_sources"]}}},
    "required": ["calcs"],
}


@dataclass
class Calc:
    """금액식 한 단계의 실행 결과."""

    formula: str
    result: int
    inputs: list[CalcInput]
    steps: list[Step]
    op: str = ""
    # 이 결과에 이미 반영된 입력의 계보: 곱한 수량, 뺀 금액 (앞 단계 #참조를 따라 이어진다)
    scaled: frozenset[int] = frozenset()
    deducted: frozenset[int] = frozenset()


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
    # 값의 출처로 인정하는 원문 (판정이 인용한 쪽 + 그 거래의 증빙 행). None이면 보여 준 원문 전체
    scope: str | None = None
    block_cache: dict[str, list[str]] = field(default_factory=dict)
    source_ids: set[str] | None = None  # 다른 판정·거래의 금액을 계산 출처로 빌리지 않는다.
    # 다른 검토 단위와 함께 쓰는 문서 (여러 거래처·계약의 행이 섞일 수 있다)
    shared_files: set[str] = field(default_factory=set)
    # 회계정책 등 모든 거래에 적용되는 공통 문서 (대상이 적히지 않은 행은 전사 정책이다)
    policy_files: set[str] = field(default_factory=set)
    # 이 묶음의 행만 남겨 보여 준 공유 문서(마감확인 등). 남은 행은 모두 이 묶음의 것이다
    unit_view_files: set[str] = field(default_factory=set)
    # 금액식 검증 문제를 모으는 중이면 목록 (출처 누락처럼 계산은 계속할 수 있는 문제를 한 번에 돌려준다)
    collect: list[str] | None = None

    def problem(self, message: str) -> None:
        """계산을 계속할 수 있는 문제: 모으는 중이면 기록하고, 아니면 바로 올린다."""
        if self.collect is None:
            raise ValueError(message)
        self.collect.append(message)

    def text(self) -> str:
        return "\n".join(t for p in self.pages.values() for t in p.values())

    def source(self, value: float, earlier: list[Calc]) -> str | None:
        """계산 입력 값의 출처: 원장 거래의 금액·수량·단가, 앞 단계 결과, 원문(scope). 없으면 None."""
        text = self.text() if self.scope is None else self.scope
        if float(value).is_integer():
            v = int(value)
            for t in self.seen.values():
                if self.source_ids is not None and t.txn_id not in self.source_ids:
                    continue
                if v in (t.amount, t.quantity, t.unit_price):
                    return f"원장 {t.txn_id}"
            return "원문" if has_value(text, v) else None
        return "원문" if has_rate(text, float(value)) else None


# ── 금액식 실행 (코드) ────────────────────────────────────────────────
def won(x: float | Decimal) -> int:
    """원 미만 반올림 (0.5는 올림). 4번 재계산과 같은 규칙."""
    return int(Decimal(str(x)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ratio(n: int, m: int) -> str:
    return str(Decimal(n) / Decimal(m))


def _month_aligned(a: date, b: date) -> bool:
    return a.day == 1 and (b + timedelta(days=1)).day == 1


def _months(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month + 1


class PremiseFailed(ValueError):
    """비교 단계가 거짓: 그 판정이 말하는 오류가 성립하지 않는다 (다시 묻고, 끝까지 유지하면 회계사 확인)."""


class FinalPremiseFailed(PremiseFailed):
    """최종 결론의 전제가 거짓: 필요한 금액 ≤ 기장액, 또는 단일 측정·계산 종류 자체의 조건 불성립.

    여러 단계 금액식 중간의 비교(품목 하나의 원가 이하 등)는 여기에 들지 않는다 (다른 부분에 오류가 있을 수 있다)."""

class JudgmentSignal(ValueError):
    """계산 검증이 판정 쪽 문제를 드러냄 (고칠 금액이 0 등). 계산만 고쳐서는 풀리지 않는다."""


class EvidenceSignal(JudgmentSignal):
    """판정의 계정 근거 인용이 금액과 맞지 않음: 오류 여부가 아니라 근거를 보강할 문제다."""


def _num(raw: Any, earlier: list[Calc]) -> float:
    """숫자 또는 "#k" (k번째 단계 결과)."""
    text = str(raw).strip().replace(",", "")
    if text.startswith("#"):
        k = int(text[1:])
        if not 1 <= k <= len(earlier):
            raise ValueError(f"{raw}: 앞 단계가 없음. #k는 이 단계보다 앞에 있는 k번째 단계의 결과다. "
                             "참조할 계산(예: prorate로 결산일 후 몫)을 먼저 단계로 두고, 그다음 단계에서 #1처럼 참조할 것")
        return earlier[k - 1].result
    try:
        value = Decimal(text)
        if not value.is_finite():
            raise ValueError("유한한 숫자가 필요함")
        return float(value)
    except InvalidOperation as exc:
        raise ValueError(f"{raw}: 숫자가 아님") from exc


def _source_period(s: Session, c: dict[str, Any], op: str) -> tuple[date, date]:
    """원문 날짜로 적은 기간: 그 판정의 인용 범위(없으면 보여 준 원문)나 이 계약서에 있어야 한다."""
    try:
        start, end = date.fromisoformat(c.get("period_from") or ""), date.fromisoformat(c.get("period_to") or "")
    except ValueError as exc:
        raise ValueError(f"{op}: period_from·period_to는 YYYY-MM-DD") from exc
    text = s.text() if s.scope is None else "\n".join(
        [s.scope, *(text for name in s.unit.contract_files for text in s.pages.get(name, {}).values())])
    for name, day in (("period_from", start), ("period_to", end)):
        if not has_date(text, day):
            raise ValueError(f"{op}: {name} {day}이 원문에 없음")
    if end < start:
        raise ValueError(f"{op}: 기간 끝이 시작보다 앞섬")
    return start, end


def run_step(s: Session, c: dict[str, Any], earlier: list[Calc]) -> Calc:
    """금액식 한 단계. 입력 값의 출처가 없거나 형식이 틀리면 ValueError (이유는 에이전트에게 돌려준다)."""
    c = {k: c.get(k) for k in _STEP["required"]}
    op = c["op"]
    inputs: list[CalcInput] = []

    if op in ESTIMATES:
        calc = estimate(s, {**c, "type": op}, earlier)
        resolved = {k: (_num(v, earlier) if isinstance(v, str) and v.strip().startswith("#") else v)
                    for k, v in c.items() if k in MEASUREMENT_FIELDS}
        calc.steps = [Step(name=op, operation=op, inputs=resolved, result=calc.result)]
        return calc

    def need(name: str, raw: Any) -> float:
        if raw is None or raw == "":
            raise ValueError(f"{op}: {name} 값이 필요함")
        value = _num(raw, earlier)
        src = "앞 단계 결과" if str(raw).strip().startswith("#") else s.source(value, earlier)
        if src is None:
            locations = [f"{file} {page}쪽" for file, pages in s.pages.items() for page, text in pages.items()
                         if (has_value(text, int(value)) if float(value).is_integer() else has_rate(text, value))]
            hint = (f". 같은 묶음의 {', '.join(locations[:4])}에는 값이 있으나 현재 인용 범위에는 없음. "
                    "해당 값의 계정·대상 관계가 맞는 구절을 quotes에 함께 인용할 것" if locations else ". " + DERIVED_HINT)
            s.problem(f"{op}: {name}={raw}의 출처가 원장·원문·앞 단계 결과에 없음{hint}")
            src = UNSOURCED
        inputs.append(CalcInput(name=name, value=value, source=src))
        return value

    if op == "sum_transactions":
        ids = list(dict.fromkeys(c["txn_ids"] or []))
        unknown = [i for i in ids if i not in s.seen or s.source_ids is not None and i not in s.source_ids]
        if not ids or unknown:
            raise ValueError(f"sum_transactions: 이 묶음의 거래가 아님 {unknown or '(없음)'}. 계약 조건이 거래처 전체 실적을 "
                             "기준으로 하면 sum_counterparty(원문 기간의 같은 거래처 원장 합계)를 쓸 것")
        result = sum(s.seen[i].amount for i in ids)
        inputs = [CalcInput(name="원장 금액", value=s.seen[i].amount, source=f"원장 {i}") for i in ids]
        return Calc(" + ".join(f"{s.seen[i].amount:,}" for i in ids), result, inputs,
                    [Step(name="거래 합계", operation="sum_transactions", result=result, txn_ids=ids)])
    if op == "sum_counterparty":  # 같은 거래처·같은 원장의 원문 기간 합계 (다른 계약의 거래 포함, 반품·음수 포함)
        start, end = _source_period(s, c, op)
        ids = sorted(s.source_ids) if s.source_ids is not None else list(s.seen)
        codes = sorted({s.seen[i].counterparty_code for i in ids if s.seen[i].counterparty_code})
        ledgers = sorted({s.seen[i].ledger for i in ids})
        if not codes:
            raise ValueError("sum_counterparty: 판정 거래의 거래처 코드가 원장에 없음")
        rows = [t for t in s.ledger if t.counterparty_code in codes and t.ledger in ledgers and start <= t.date <= end]
        result = sum(t.amount for t in rows)
        where = f"원장 {'·'.join(ledgers)} 거래처 {'·'.join(codes)} {start}~{end} {len(rows)}건"
        inputs = [CalcInput(name="거래처 원장 합계", value=result, source=where)]
        # 3·4번은 Case 안 거래로만 합계를 다시 계산하므로, 코드가 원장 전체로 낸 합계를 출처 있는 입력값으로 넘긴다.
        return Calc(f"거래처 원장 합계 {result:,} ({where})", result, inputs,
                    [Step(name=f"거래처 원장 합계 ({where})", operation="source_value", inputs={"a": str(result)},
                          result=result)])
    if op == "multiply":
        factors = [need(f"인수{k}", f) for k, f in enumerate(c["factors"] or [], start=1)]
        if len(factors) < 2:
            raise ValueError("multiply: 인수가 둘 이상 필요함")
        value = Decimal(1)
        for f in factors:
            value *= Decimal(str(f))
        result = won(value)
        return Calc(" × ".join(f"{f:,.0f}" if float(f).is_integer() else f"{f:g}" for f in factors), result,
                    inputs, [Step(name="곱", operation="multiply", inputs={"factors": [str(f) for f in factors]},
                                  result=result)])
    def first(name: str) -> float:
        """a를 비우고 금액을 amount나 거래(txn_ids)로 적은 단계: 그 값을 a로 쓴다 (값의 출처 확인은 그대로)."""
        if c.get(name) not in (None, ""):
            return need(name, c[name])
        if c.get("amount") not in (None, ""):
            return need("amount", c["amount"])
        ids = list(dict.fromkeys(c.get("txn_ids") or []))
        if ids and all(i in s.seen and (s.source_ids is None or i in s.source_ids) for i in ids):
            inputs.extend(CalcInput(name="원장 금액", value=s.seen[i].amount, source=f"원장 {i}") for i in ids)
            return float(sum(s.seen[i].amount for i in ids))
        return need(name, None)

    if op == "divide":
        a, b = first("a"), need("b", c["b"])
        if not b:
            raise ValueError("divide: 0으로 나눌 수 없음")
        result = won(Decimal(str(a)) / Decimal(str(b)))
        return Calc(f"{a:,.0f} ÷ {b:g}", result, inputs,
                    [Step(name="나눗셈", operation=op, inputs={"a": str(a), "b": str(b)}, result=result)])
    if op == "subtract":
        a, b = first("a"), need("b", c["b"])
        result = won(Decimal(str(a)) - Decimal(str(b)))
        return Calc(f"{a:,.0f} − {b:,.0f}", result, inputs,
                    [Step(name="차감", operation=op, inputs={"a": str(a), "b": str(b)}, result=result)])
    if op == "allocate_parts":
        # [총대가, 해당 항목 가격, 다른 항목 가격…]: 원문에 항목별 가격만 있고 합계가 따로 없을 때. 합계는 코드가 더한다.
        # 4번 재검산은 기존 allocate 형식([총대가, 해당 가격, 합계])으로 기록한다.
        values = [need(f"인수{k}", f) for k, f in enumerate(c["factors"] or [], start=1)]
        if len(values) < 3 or any(v < 0 for v in values[1:]) or sum(values[1:]) <= 0:
            raise ValueError("allocate_parts: [총대가, 해당 항목 가격, 다른 항목 가격…]가 필요함 (가격은 0 이상, 다른 항목 1개 이상)")
        total_weight = won(sum(Decimal(str(v)) for v in values[1:]))
        result = won(Decimal(str(values[0])) * Decimal(str(values[1])) / Decimal(total_weight))
        return Calc(f"{values[0]:,.0f} × {values[1]:,.0f} ÷ ({' + '.join(f'{v:,.0f}' for v in values[1:])})", result,
                    inputs, [Step(name="비례 배분", operation="allocate",
                                  inputs={"factors": [str(values[0]), str(values[1]), str(total_weight)]}, result=result)])
    if op in {"add", "allocate"}:
        values = [need(f"인수{k}", f) for k, f in enumerate(c["factors"] or [], start=1)]
        if op == "add":
            if len(values) < 2:
                raise ValueError("add: 인수가 둘 이상 필요함")
            result = won(sum(Decimal(str(v)) for v in values))
        else:
            if len(values) != 3 or values[2] <= 0 or not 0 <= values[1] <= values[2]:
                raise ValueError("allocate: [총대가, 배분가중치, 전체가중치]가 필요함 (0 ≤ 가중치 ≤ 전체)")
            result = won(Decimal(str(values[0])) * Decimal(str(values[1])) / Decimal(str(values[2])))
        return Calc(f"{op}({', '.join(map(str, values))})", result, inputs,
                    [Step(name="합계" if op == "add" else "비례 배분", operation=op,
                          inputs={"factors": [str(v) for v in values]}, result=result)])
    if op == "source_value":
        result = won(Decimal(str(need("a", c["a"]))))
        return Calc(f"원문 금액 {result:,}", result, inputs,
                    [Step(name="출처 금액", operation=op, inputs={"a": str(result)}, result=result)])
    if op == "check_greater":  # a > b 여야 오류가 성립 (예: 실적 합계 > 장려금 기준)
        a, b = need("a", c["a"]), need("b", c["b"])
        if not a > b:
            raise PremiseFailed(f"check_greater: {a:,.0f} > {b:,.0f}가 아님 — 이 판정의 전제가 성립하지 않음")
        return Calc(f"{a:,.0f} > {b:,.0f}", int(a), inputs, [])
    if op == "prorate":
        raw_amount = c["amount"] if c["amount"] not in (None, "") else c["a"]  # a에 적어도 받는다
        ids = list(dict.fromkeys(c.get("txn_ids") or []))
        if raw_amount in (None, "") and ids and all(i in s.seen and (s.source_ids is None or i in s.source_ids) for i in ids):
            # 금액 대신 거래를 적은 안분 단계: 그 거래들의 원장 금액을 안분한다 (type prorate와 같은 뜻)
            amount = sum(s.seen[i].amount for i in ids)
            inputs += [CalcInput(name="원장 금액", value=s.seen[i].amount, source=f"원장 {i}") for i in ids]
        else:
            amount = int(need("amount", raw_amount))
        start, end = _source_period(s, c, op)
        inputs += [CalcInput(name=name, value=day.isoformat(), source="원문")
                   for name, day in (("period_from", start), ("period_to", end))]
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


# 보여 준 원문 어디에도 없는 값: 계산으로 만든 값을 원문 값처럼 적은 경우가 대부분이다
DERIVED_HINT = ("보여 준 원문 어디에도 없는 값임. 차액·합계·곱·비율·개월 수처럼 계산으로 얻은 값이면 숫자로 적지 말고 "
                "원문 값을 넣은 앞 단계(subtract·add·multiply·divide·allocate)를 만들어 #번호로 참조할 것. "
                "결산일 후 몫은 prorate, 결산일까지 경과분은 subtract(금액, prorate 결과)로 계산할 것. "
                "배분의 전체 가격 합계가 원문에 없으면 allocate_parts(총대가, 해당 항목 가격, 다른 항목 가격…)를 쓸 것")
UNSOURCED = "출처 미확인"  # 출처를 찾지 못한 입력 (문제로 모아 돌려주고, 계산은 확인용으로만 이어 간다)


def _count_key(value: float) -> int | None:
    """수량으로 볼 수 있는 값(1보다 큰 정수)만 계보에 남긴다."""
    return int(value) if float(value).is_integer() and value > 1 else None


def _lineage(s: Session, c: dict[str, Any], calc: Calc, done: list[Calc]) -> str | None:
    """앞 단계 결과에 이미 반영된 수량을 같은 결과에 다시 곱하는지 본다. 계보는 #참조를 따라 이어진다.

    같은 율을 다시 쓰는 것(현재가치 뒤 이자 계산 등)은 정상이므로 율·금액은 보지 않고 수량(개수)만 본다."""
    parents = {int(v.strip()[1:]) for name, raw in c.items()
               for v in (raw if isinstance(raw, list) and name == "factors" else [raw])
               if isinstance(v, str) and v.strip().startswith("#") and v.strip()[1:].isdigit()}
    parents = {k for k in parents if 1 <= k <= len(done)}
    scaled = set().union(*(done[k - 1].scaled for k in parents))
    deducted = set().union(*(done[k - 1].deducted for k in parents))
    direct = [i for i in calc.inputs if i.source != "앞 단계 결과" and isinstance(i.value, (int, float))]
    op, problem = c.get("op"), None
    if op in ESTIMATES:
        scaled |= {k for i in direct if i.name == "수량" and (k := _count_key(i.value)) is not None}
    elif op == "multiply":
        for i in direct:
            key = _count_key(i.value)
            if key is not None and key in scaled:
                problem = (f"multiply: 수량 {key:,}이 앞 단계 결과에 이미 반영됨. 같은 수량을 두 번 곱하지 말 것 "
                           "(측정 연산의 quantity와 곱셈 중 한 곳에만 적용)")
            ledger = i.source.removeprefix("원장 ") if i.source.startswith("원장 ") else None
            if key is not None and ledger in s.seen and s.seen[ledger].quantity == i.value:
                scaled.add(key)
    elif op == "divide":
        scaled -= {k for i in direct if i.name == "b" and (k := _count_key(i.value)) is not None}
    elif op == "subtract":
        deducted |= {won(i.value) for i in direct if i.name == "b"}
    calc.scaled, calc.deducted = frozenset(scaled), frozenset(deducted)
    return problem


def run_amount(s: Session, steps: list[dict[str, Any]]) -> list[Calc]:
    """금액식 전체. 마지막 단계(비교 제외)의 결과가 수정 금액이다.

    출처 누락·계보 문제처럼 계산을 이어 갈 수 있는 문제는 모두 모아 한 번에 올린다 (재질문 한 번에 고칠 수 있게)."""
    outer = s.collect is None
    if outer:
        s.collect = []
    done: list[Calc] = []

    def tagged(k: int, start: int) -> None:
        s.collect[start:] = [f"금액식 {k}단계: {m}" for m in s.collect[start:]]

    try:
        for k, c in enumerate(steps, start=1):
            start = len(s.collect)
            try:
                calc = run_step(s, c, done)
                # 숫자로 바꾼 뒤에도 앞 단계 참조를 보존해 독립 검산에서 연결까지 확인한다.
                refs = {}
                for name, raw in c.items():
                    values = enumerate(raw) if isinstance(raw, list) and name == "factors" else [(None, raw)]
                    for index, value in values:
                        if isinstance(value, str) and value.strip().startswith("#"):
                            target = int(value.strip()[1:])
                            if done[target - 1].steps:
                                path = f"{name}.{index}" if index is not None else name
                                if c.get("op") == "prorate" and name in {"amount", "a"}:
                                    path = "factors.0"  # 안분은 4번에 곱셈으로 전달한다.
                                refs[path] = sum(len(v.steps) for v in done[:target])
                if calc.steps:
                    calc.steps[0].input_refs = refs
                calc.op = c.get("op") or ""
                if problem := _lineage(s, c, calc, done):
                    s.collect.append(problem)
                tagged(k, start)
                done.append(calc)
            except PremiseFailed as exc:
                tagged(k, start)
                if s.collect:  # 출처가 확인되지 않은 값으로 낸 비교는 결론이 아니다
                    raise ValueError(" / ".join(s.collect)) from exc
                raise PremiseFailed(f"금액식 {k}단계: {exc}") from exc
            except (ValueError, ArithmeticError, TypeError) as exc:
                tagged(k, start)
                raise ValueError(" / ".join([*s.collect, f"금액식 {k}단계: {exc}"])) from exc
        if outer and s.collect:
            raise ValueError(" / ".join(s.collect))
        return done
    finally:
        if outer:
            s.collect = None


def _step(op: str, **kw: Any) -> dict[str, Any]:
    return {"op": op, "txn_ids": [], "factors": [], "a": None, "b": None, "amount": None,
            "period_from": None, "period_to": None} | kw


def _refs(step: dict[str, Any]) -> list[int]:
    """단계가 참조한 앞 단계 번호들 ("#k")."""
    out = []
    for value in step.values():
        for v in value if isinstance(value, list) else [value]:
            if isinstance(v, str) and re.fullmatch(r"\s*#\d+\s*", v):
                out.append(int(v.strip()[1:]))
    return out


def _with_implicit_total(steps: list[dict[str, Any]], total: dict[str, Any]) -> list[dict[str, Any]]:
    """다른 계산 종류는 1단계가 거래 합계라, 모델이 steps에서도 #1을 "거래 합계"로 쓰는 일이 있다
    (1단계에서 #1을 참조하고 다음 단계는 #2를 참조). 자기 자신이나 뒤 단계를 참조하는 단계가 있고,
    맨 앞에 거래 합계 단계를 넣으면 모든 참조가 앞 단계를 가리키게 될 때만 그 단계를 넣는다."""
    refs = [_refs(st) for st in steps]
    if not any(r >= k for k, rs in enumerate(refs, start=1) for r in rs):
        return steps
    if any(st.get("op") in ("sum_transactions", "sum_counterparty") for st in steps):
        return steps  # 합계 단계를 직접 둔 답은 #1을 암묵적 합계로 쓴 것이 아니다 (번호를 밀면 엉뚱한 단계를 가리킨다)
    if all(r <= k for k, rs in enumerate(refs, start=1) for r in rs) and total.get("txn_ids"):
        return [total, *steps]
    return steps


def calc_steps(c: dict[str, Any], order: tuple[str, str] = ("#1", "#2")) -> list[dict[str, Any]]:
    """계산 종류 → 금액식 단계. 값의 출처 확인과 실행은 run_amount가 한다."""
    kind, ids = c.get("type"), list(c.get("txn_ids") or [])
    total = _step("sum_transactions", txn_ids=ids)
    if kind == "steps":
        steps = c.get("steps") or []
        if not 1 <= len(steps) <= 12:
            raise ValueError("steps: 1~12단계가 필요함")
        return _with_implicit_total(steps, total)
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


NOT_AN_ERROR = "고칠 것이 없음 (오류가 아니면 findings에서 뺄 것)"


def estimate(s: Session, c: dict[str, Any], earlier: list[Calc] | None = None) -> Calc:
    """추정 측정 (회계기준의 측정 방법). 값마다 출처를 확인하고 식은 코드가 정한다."""
    kind = c.get("type")
    earlier = earlier or []
    inputs: list[CalcInput] = []

    def val(name: str, label: str, sourced: bool = True) -> Decimal:
        raw = c.get(name)
        if raw is None or str(raw).strip() == "":
            raise ValueError(f"{kind}: {name} 값이 필요함")
        v = _num(raw, earlier)
        src = ("앞 단계 결과" if str(raw).strip().startswith("#") else s.source(v, earlier)) if sourced else "날짜로 센 값"
        if src is None:
            s.problem(f"{kind}: {name}={raw}의 출처가 원장·인용한 원문·그 거래의 증빙 행에 없음")
            src = UNSOURCED
        inputs.append(CalcInput(name=label, value=v, source=src))
        return Decimal(str(v))

    def count(name: str, label: str, sourced: bool = True) -> int:
        n = val(name, label, sourced)
        if n != n.to_integral_value() or n < 0:
            raise ValueError(f"{kind}: {name}는 0 이상의 정수")
        return int(n)

    if kind == "present_value":  # 정기 지급액의 현재가치
        pay, r, n = val("payment", "회당 지급액"), val("rate", "기간당 할인율"), count("periods", "지급 횟수")
        if not 0 < n <= 10000 or r <= -1:
            raise ValueError("present_value: 기간·할인율 범위가 잘못됨")
        begin = c.get("timing") == "begin"
        factor = sum(1 / (1 + r) ** (k - begin) for k in range(1, n + 1))
        result = won(pay * factor)
        return Calc(f"{pay:,.0f} × 현가계수(율 {r:g}, {n}회, {'기초' if begin else '기말'} 지급)", result, inputs, [])
    if kind == "effective_interest":  # 기초 금액 × 유효이자율, 경과 기간만큼 누적 (이자율이 없으면 만기 금액으로 역산)
        # 경과 기간 수는 원문에 적히지 않고 날짜로 센다: 출처 대신 전체 기간 수 이하인지 본다
        start, done = val("start_amount", "기초 금액"), count("elapsed", "경과 기간 수", sourced=False)
        if done > 10000:
            raise ValueError("effective_interest: 경과 기간 범위가 잘못됨")
        if c.get("rate") not in (None, ""):
            r = val("rate", "기간당 이자율")
            note = f"율 {r:g}"
        else:
            end, n = val("end_amount", "만기 금액"), count("periods", "전체 기간 수")
            if not start or not n:
                raise ValueError("effective_interest: 기초 금액·전체 기간 수는 0이 아니어야 함")
            if done > n:
                raise ValueError(f"effective_interest: 경과 기간 {done}이 전체 기간 {n}보다 큼")
            r = Decimal(str((float(end) / float(start)) ** (1 / n) - 1))
            note = f"{end:,.0f}/{start:,.0f}의 {n}기간 유효이자율"
        if r <= -1:
            raise ValueError("effective_interest: 이자율은 -1보다 커야 함")
        result = won(start * ((1 + r) ** done - 1))
        return Calc(f"{start:,.0f} × ((1 + {note})^{done} − 1)", result, inputs, [])
    if kind == "lower_of_cost_nrv":  # 수량 × max(0, 원가 − (판매가 − 판매비))
        q, cost = val("quantity", "수량"), val("unit_cost", "단위 원가")
        price, sell = val("unit_price", "단위 판매가"), val("unit_selling_cost", "단위 판매비")
        loss = cost - (price - sell)
        if loss <= 0:
            raise PremiseFailed(f"순실현가능가치 {price - sell:,.0f} ≥ 원가 {cost:,.0f} — {NOT_AN_ERROR}")
        return Calc(f"{q:,.0f} × ({cost:,.0f} − ({price:,.0f} − {sell:,.0f}))", won(q * loss), inputs, [])
    if kind == "expected_value":  # 수량 × Σ(확률 × 금액)
        q = val("quantity", "수량") if c.get("quantity") not in (None, "") else Decimal(1)
        outcomes = c.get("outcomes") or []
        if not outcomes:
            raise ValueError("expected_value: outcomes(확률, 금액) 목록이 필요함")
        terms = []
        for k, o in enumerate(outcomes, start=1):
            p = _num(o.get("probability"), [])
            if not 0 <= p <= 1:
                raise ValueError("expected_value: 확률은 0~1")
            if s.source(p, []) is None:
                s.problem(f"expected_value: 결과{k} 확률 {o.get('probability')}의 출처가 인용한 원문에 없음")
            a = _num(o.get("amount"), [])
            if a and s.source(a, []) is None:  # 0원 결과는 출처를 따지지 않는다
                s.problem(f"expected_value: 결과{k} 금액 {o.get('amount')}의 출처가 인용한 원문에 없음")
            inputs += [CalcInput(name=f"결과{k} 확률", value=p, source="원문"),
                       CalcInput(name=f"결과{k} 금액", value=a, source="원문")]
            terms.append((Decimal(str(p)), Decimal(str(a))))
        if abs(sum(p for p, _ in terms) - 1) > Decimal("0.0001"):
            raise ValueError(f"expected_value: 확률 합이 1이 아님 ({sum(p for p, _ in terms):g})")
        result = won(q * sum(p * a for p, a in terms))
        return Calc(f"{q:,.0f} × (" + " + ".join(f"{p:g}×{a:,.0f}" for p, a in terms) + ")", result, inputs, [])
    if kind == "recoverable_shortfall":  # max(0, 잔액 − 회수 가능액)
        bal, rec = val("balance", "장부 잔액"), val("recoverable", "회수 가능액")
        if bal <= rec:
            raise PremiseFailed(f"회수 가능액 {rec:,.0f} ≥ 잔액 {bal:,.0f} — {NOT_AN_ERROR}")
        return Calc(f"{bal:,.0f} − {rec:,.0f}", won(bal - rec), inputs, [])
    raise ValueError(f"모르는 계산 종류 {kind}")


def less_booked(s: Session, c: dict[str, Any], calcs: list[Calc]) -> list[Calc]:
    """이미 기장한 금액을 뺀다 (booked가 있을 때). 필요한 금액이 기장액 이하면 고칠 것이 없다."""
    raw = c.get("booked")
    if raw is None or str(raw).strip() == "":
        return calcs
    booked = _num(raw, calcs)
    src = s.source(booked, calcs)
    if src is None:
        raise ValueError(f"booked={raw}의 출처가 원장·인용한 원문·그 거래의 증빙 행에 없음")
    money = [c for c in calcs if c.op != "check_greater"]
    if money and won(booked) in money[-1].deducted:
        # 기장액을 빼는 길은 하나다: 금액식이 같은 기장액을 이미 뺐으면 다시 빼지 않는다 (같은 금액을 두 번 빼는 것은 맞는 계산이 아니다).
        net = amount_of(calcs) or 0
        if net <= 0:
            raise FinalPremiseFailed(f"기장액 {booked:,.0f}을 반영한 결과 {net:,} ≤ 0 — {NOT_AN_ERROR}")
        return calcs
    need = amount_of(calcs) or 0
    if need < booked and c.get("_reverses_booked"):
        # 과다 기장: 분개가 기장 계정을 대변에 두어 되돌린다 (예: 감가상각비 과다 → 누계액 / 감가상각비). 차이는 기장 − 필요.
        result = won(Decimal(str(booked)) - Decimal(need))
        return [*calcs, Calc(f"기장 {booked:,.0f} − {need:,}", result,
                             [CalcInput(name="기장액", value=booked, source=src)],
                             [Step(name="과다 기장액", operation="subtract",
                                   inputs={"a": str(booked), "b": str(need)}, result=result,
                                   input_refs={"b": sum(len(v.steps) for v in calcs)})], op="subtract")]
    if need <= booked:
        raise FinalPremiseFailed(f"필요한 금액 {need:,} ≤ 기장액 {booked:,.0f} — {NOT_AN_ERROR}")
    result = won(Decimal(need) - Decimal(str(booked)))
    return [*calcs, Calc(f"{need:,} − 기장 {booked:,.0f}", result,
                         [CalcInput(name="기장액", value=booked, source=src)],
                         [Step(name="기장액 차감", operation="subtract",
                               inputs={"a": str(need), "b": str(booked)}, result=result,
                               input_refs={"a": sum(len(v.steps) for v in calcs)})], op="subtract")]


def run_calc(s: Session, c: dict[str, Any] | None) -> list[Calc]:
    """계산 종류와 값으로 수정 금액을 계산한다 (코드가 정한 식). 계산을 이어 갈 수 있는 문제는 모아 한 번에 올린다."""
    if not c:
        raise ValueError("calc(계산 종류와 값)가 없음")
    outer = s.collect is None
    if outer:
        s.collect = []
    try:
        try:
            if c.get("type") in ESTIMATES:
                calcs = run_amount(s, [{**c, "op": c["type"]}])
            elif c.get("type") == "amount_diff":  # 어느 쪽이 큰지는 계산해 봐야 안다
                first = run_amount(s, calc_steps(c)[:2])
                s.collect.clear()  # 순서만 정하는 계산: 같은 문제는 아래 계산에서 다시 모인다
                calcs = run_amount(s, calc_steps(c, ("#1", "#2") if first[0].result >= first[1].result else ("#2", "#1")))
            else:
                calcs = run_amount(s, calc_steps(c))
        except PremiseFailed as exc:
            # 단일 계산 종류(측정·장려금 기준 등)의 조건 불성립은 최종 결론이다. 복합 금액식(steps) 중간의 비교는 아니다.
            if c.get("type") != "steps" and not isinstance(exc, FinalPremiseFailed):
                raise FinalPremiseFailed(str(exc)) from exc
            raise
        try:
            calcs = less_booked(s, c, calcs)
        except PremiseFailed as exc:
            if s.collect:
                raise ValueError(" / ".join(s.collect)) from exc
            raise
        if s.collect:
            raise ValueError(" / ".join(s.collect))
        return calcs
    finally:
        if outer:
            s.collect = None


# ── 프롬프트 ─────────────────────────────────────────────────────────
def _doc_text(pages: dict[int, str], limit: int) -> str:
    body = "\n".join(f"[page {p}]\n{t}" for p, t in sorted(pages.items()))
    return body if len(body) <= limit else body[:limit] + "\n…(이하 생략)"


def document_list(matching: MatchingResult) -> list[dict[str, Any]]:
    """입력 폴더의 모든 문서 (1번 해석 요약). 1번에서 어느 거래에도 안 이어진 문서는 표시한다."""
    refs: dict[str, tuple[DocumentRef, str]] = {}
    for b in matching.bundles:
        for d in [*b.contract_documents, *b.evidence_documents, *b.other_documents]:
            refs.setdefault(d.file_name, (d, f"계약 {b.contract_no}"))
        for context in b.accounting_contexts:
            refs.setdefault(context.file_name, (DocumentRef(file_name=context.file_name, role="evidence"),
                                                f"계약 {b.contract_no}의 적용 범위 자료 (발생·이행 증빙 아님)"))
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


def counterparty_summary(s: Session) -> list[dict[str, Any]]:
    """같은 거래처의 원장 전체 요약 (코드 계산): 원장·계약번호별 건수·합계, 음수(반품·취소) 건수·합계, 기간.
    거래처 전체 실적을 기준으로 하는 조건을 판단할 수 있게 사실로 보여 준다."""
    codes = {t.counterparty_code for t in s.unit.txns if t.counterparty_code}
    mine = {t.txn_id for t in s.unit.txns}
    groups: dict[tuple[str, str, str], list[Transaction]] = {}
    for t in s.ledger:
        if t.counterparty_code in codes:
            groups.setdefault((t.counterparty_code, t.ledger, t.contract_no or "(계약번호 없음)"), []).append(t)
    out = []
    for (code, ledger, contract), rows in sorted(groups.items()):
        negative = [t for t in rows if t.amount < 0]
        out.append({"counterparty_code": code, "ledger": ledger, "contract_no": contract, "count": len(rows),
                    "sum": sum(t.amount for t in rows), "negative_count": len(negative),
                    "negative_sum": sum(t.amount for t in negative),
                    "from": min(t.date for t in rows).isoformat(), "to": max(t.date for t in rows).isoformat(),
                    "in_this_unit": any(t.txn_id in mine for t in rows)})
    return out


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
        "[이 계약·기간에 연결한 범위 자료: accounting_state는 기장 상태, contract_term은 약정 조건·총액. 발생·이행의 증명이 아님]\n"
        + json.dumps([c.model_dump(mode="json") for c in u.accounting_contexts], ensure_ascii=False),
        "[회사 회계정책]\n" + pol,
        "[이 묶음의 모든 거래]\n" + json.dumps([_txn_row(t) for t in u.txns], ensure_ascii=False),
        "[같은 거래처의 원장 요약 (코드 계산, 다른 계약 거래 포함)]\n" + json.dumps(counterparty_summary(s), ensure_ascii=False),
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


def _id_rows(s: Session, ids: list[str]) -> str | None:
    """발생 오류의 반증: 판정한 거래마다 1번이 이은 증빙에 그 거래의 전표번호가 적힌 행이 있으면,
    발생 근거가 없다는 판정은 원문과 맞지 않는다. 모든 거래가 그렇다면 → 설명, 아니면 None."""
    shown = []
    for i in ids:
        match = s.unit.matches.get(i)
        docs = match.documents if match else []
        files = [d.file_name for d in docs if d.role == "evidence" and d.file_name in s.pages]
        hit = next((h for f in files if (h := find_row(s.seen[i], s.pages[f])) and i in h[1]), None)
        if hit is None:
            return None
        shown.append(i)
    return ", ".join(shown[:5]) + (f" 외 {len(shown) - 5}건" if len(shown) > 5 else "")


def _quotes(s: Session, raw: list[dict[str, Any]]) -> list[Quote]:
    out = []
    for q in raw:
        pages = s.pages.get(q["file"])
        if not pages:
            continue
        text = q["text"]
        page = _locate(text, pages, q["page"])
        if page is None and (plain := without_inserted_labels(text)) != text:
            # 원문 표에 없는 "항목명: 값" 콜론만 다르면 같은 구절이다. 이후 검증은 원문 그대로의 구간으로 한다.
            if (page := _locate(plain, pages, q["page"])) is not None:
                text = source_quote(plain, pages, page) or plain
        if page is not None:
            out.append(Quote(file_name=q["file"], page=page, text=text))
    return out


def _locate(text: str, pages: dict[int, str], page: int | None) -> int | None:
    found = find_quote(text, pages, page)
    if found is None and (frag := quote_fragments(text, pages, page)):
        found = frag[0]
    return found


VALUE_SOURCE_MAX_CHARS = 400  # 값 출처 행은 한 행·한 칸 묶음이다 (쪽 전체를 출처로 삼지 않는다)
_CORPORATE = re.compile(r"주식회사|\(주\)|㈜")


def _target_marks(s: Session, ids: list[str]) -> list[str]:
    """판정 대상을 가리키는 식별자: 전표번호, 계약번호, 거래처명(법인 표기 제외), 품목코드."""
    rows = [s.seen[i] for i in ids if i in s.seen]
    names = [*s.unit.counterparty_names, *(t.counterparty_name or "" for t in rows)]
    marks = [*ids, s.unit.contract_no or "", *(t.contract_no or "" for t in rows), *(t.item_code or "" for t in rows),
             *names, *(_CORPORATE.sub("", n).strip() for n in names)]
    return [m for m in dict.fromkeys(m.strip() for m in marks) if len(m) >= 2]


def _other_marks(s: Session, own: list[str]) -> list[str]:
    """원장의 다른 거래처·계약·전표를 가리키는 식별자 (이 판정의 식별자는 뺀다)."""
    names = [t.counterparty_name or "" for t in s.ledger]
    marks = [*(t.txn_id for t in s.ledger), *(t.contract_no or "" for t in s.ledger),
             *names, *(_CORPORATE.sub("", n).strip() for n in names)]
    mine = set(own)
    return [m for m in dict.fromkeys(m.strip() for m in marks) if len(m) >= 2 and m not in mine]


def _value_sources(s: Session, raw: list[dict[str, Any]], ids: list[str]) -> tuple[list[Quote], list[str]]:
    """계산 값의 출처 행을 확인한다 → (확인한 행, 문제). 행이 원문에 있고, 값이 그 행에 있고,
    여러 대상이 함께 실린 문서라면 그 행에 판정 대상의 식별자가 있어야 한다.
    회계정책 문서는 모든 거래에 적용되므로 대상이 적히지 않은 행을 인정하고, 다른 대상만 적힌 행은 거절한다."""
    found, problems = [], []
    marks = _target_marks(s, ids)
    others: list[str] | None = None  # 정책 문서 행을 볼 때만 만든다
    for k, v in enumerate(raw or [], start=1):
        label = f"value_sources {k}({v.get('value')})"
        text = (v.get("text") or "").strip()
        if not text or len(text) > VALUE_SOURCE_MAX_CHARS:
            problems.append(f"{label}: 값이 적힌 행 하나만 적을 것 ({VALUE_SOURCE_MAX_CHARS}자 이내)")
            continue
        hit = _quotes(s, [{"file": v.get("file"), "page": v.get("page"), "text": text}])
        if not hit:
            problems.append(f"{label}: 그 행을 원문에서 찾지 못함 (원문 그대로 옮길 것)")
            continue
        row = source_quote(hit[0].text, s.pages[hit[0].file_name], hit[0].page) or hit[0].text
        try:  # 기간 계산(period_from·period_to)의 날짜도 계산 입력이다: 날짜면 그 날짜가 행에 있는지 본다
            day = date.fromisoformat(str(v.get("value") or "").strip())
        except ValueError:
            day = None
        if day is not None:
            present = has_date(row, day)
        else:
            try:
                number = _num(v.get("value"), [])
            except ValueError:
                problems.append(f"{label}: 값이 숫자나 YYYY-MM-DD 날짜가 아님")
                continue
            if number == 0:  # 0원 결과(무상 처리 등)는 출처를 따지지 않는다 (expected_value와 같은 규칙)
                continue
            present = has_value(row, int(number)) if float(number).is_integer() else has_rate(row, number)
        if not present:
            anywhere = day is None and any(
                has_value(text, int(number)) if float(number).is_integer() else has_rate(text, number)
                for pages in s.pages.values() for text in pages.values())
            problems.append(f"{label}: 그 값이 적힌 행이 아님" + ("" if day is not None or anywhere else
                            " — 원문 어디에도 없는 값. 계산으로 만든 값은 value_sources에 넣지 말고 steps로 만들 것"))
            continue
        own = any(_literal_token(m, row) for m in marks)
        if hit[0].file_name in s.policy_files and not own:
            others = _other_marks(s, marks) if others is None else others
            if mentioned := [m for m in others if _literal_token(m, row)][:3]:
                problems.append(f"{label}: 회계정책 문서의 이 행은 다른 거래처·계약({', '.join(mentioned)})에 대한 내용임. "
                                "이 판정 대상에 적용되는 정책 행을 옮길 것")
                continue
        elif hit[0].file_name in s.shared_files and not own:
            problems.append(f"{label}: 여러 거래처·계약이 함께 있는 문서의 행에는 이 판정의 거래처·계약번호·전표번호가 함께 "
                            "있어야 함 (대상이 적힌 머리글까지 포함한 연속 구간을 옮길 것)")
            continue
        found.append(Quote(file_name=hit[0].file_name, page=hit[0].page, text=row))
    return found, problems


def _scope(s: Session, quotes: list[Quote], ids: list[str]) -> str:
    """값의 출처로 인정하는 원문: 판정이 인용한 쪽(쪽이 없으면 그 문서 전체)과 그 거래의 증빙 행."""
    parts = []
    for q in quotes:
        pages = s.pages.get(q.file_name, {})
        # 같은 페이지의 다른 거래처·다른 가정 값까지 계산 출처로 넓히지 않는다.
        actual = source_quote(q.text, pages, q.page)
        if actual is not None:
            parts.append(actual)
    for i in ids:
        parts.extend(_voucher_blocks(s, i))
    return "\n".join(dict.fromkeys(parts))


def _voucher_blocks(s: Session, txn_id: str) -> list[str]:
    """전표번호부터 다음 전표번호 직전까지를 한 행의 출처로 삼는다."""
    if txn_id in s.block_cache:
        return s.block_cache[txn_id]
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(t.txn_id) for t in s.ledger) + r")(?![\w-])")
    out = []
    match = s.unit.matches.get(txn_id)
    for ref in match.documents if match else []:
        if ref.role != "evidence":
            continue
        for page in s.pages.get(ref.file_name, {}).values():
            positions = list(pattern.finditer(page))
            for k, found in enumerate(positions):
                if found.group() == txn_id:
                    out.append(page[found.start():positions[k+1].start() if k+1 < len(positions) else len(page)])
    s.block_cache[txn_id] = out
    return out


_CODE = re.compile(r"[A-Za-z]+\s*[-_/]?\s*\d|\d+\s*[-_/]\s*[A-Za-z0-9]")


def _event_identifier(shared: str, txns: list[Transaction]) -> bool:
    """중복 판정의 근거로 인정할 '같은 기초 사건'의 식별자인가: 작업·송장·주문번호 같은 코드여야 하고,
    전표마다 원장 적요·품목명에 그대로 적힌 설명("1월 운반비 정산")이면 아니다. 같은 적요는 같은 사건의 증거가 아니다."""
    key = re.sub(r"\s+", "", unicodedata.normalize("NFC", shared))
    for t in txns:
        for text in (t.memo, t.item_name):
            if text and key and key in re.sub(r"\s+", "", unicodedata.normalize("NFC", text)):
                return False
    return bool(_CODE.search(shared))


def _separate_performance(s: Session, ids: list[str]) -> bool:
    """각 전표가 서로 다른 날짜의 독립된 이행 명세로 확인되는지 본다. 중복을 무조건 배제하지는 않는다."""
    if len(ids) < 2 or len({s.seen[i].date for i in ids}) != len(ids):
        return False
    for i in ids:
        t = s.seen[i]
        if not any(_completion_witness(block, t.date) and any(has_value(block, a) for a in _amounts(t))
                   for block in _voucher_blocks(s, i)):
            return False
    return True


def _completion_witness(block: str, day: date) -> bool:
    """완료·수령 항목에 직접 적힌 날짜만 사용한다. 거래일을 미확정 완료일로 대신하지 않는다."""
    label = r"(?:완료[·\s]*수령(?:일)?|이행[·\s]*검수(?:일)?|완료일|수령일|인수완료(?:일)?|completed|delivered)"
    value = r"(?P<day>\d{4}\s*(?:[-./]\s*\d{1,2}\s*[-./]\s*\d{1,2}|년\s*\d{1,2}월\s*\d{1,2}일))"
    for found in re.finditer(r"(?<!\w)"+label+r"\s*(?:(?:[:：]|on|date)\s*)*"+value,block,re.I):
        before, after = block[max(0,found.start()-20):found.start()], block[found.end():found.end()+20]
        if re.search(r"(?:not(?:\s+yet)?|never|예정|미확인)\s+$",before,re.I):
            continue
        if re.match(r"\s*[([]?\s*(?:예정|미확정|미확인|pending|estimated|planned)",after,re.I):
            continue
        if has_date(found["day"],day):
            return True
    return False


def amount_of(calcs: list[Calc]) -> int | None:
    """수정 금액: 비교가 아닌 마지막 단계의 결과 (0이면 고칠 것이 없다)."""
    money = [c for c in calcs if c.op != "check_greater"]
    return money[-1].result if money and money[-1].result else None


SAME_TREATMENT = ("기준상 처리와 회사 처리가 같거나 차이가 미확정인데 issue로 답함. "
                  "원문·계산으로 같은 처리임이 확인되면 ok 또는 생략하고, 사실이 부족하면 insufficient, 실제 해석 차이가 있으면 judgment로 재분류할 것")

_WON_UNITS = [(r"(\d[\d,]*(?:\.\d+)?)\s*억\s*(?:(\d[\d,]*)\s*만)?\s*원?", None),
              (r"(\d[\d,]*(?:\.\d+)?)\s*백만\s*원", 1_000_000), (r"(\d[\d,]*(?:\.\d+)?)\s*천만\s*원", 10_000_000),
              (r"(\d[\d,]*(?:\.\d+)?)\s*만\s*원", 10_000), (r"(\d[\d,]*)\s*원", 1)]


def narrative_amounts(text: str) -> set[int]:
    """설명 문장에 적힌 원화 금액 (1,234원·1억 2,000만원·600백만원 등). 1,000원 미만은 금액으로 보지 않는다."""
    found: set[int] = set()
    rest = text
    for pattern, unit in _WON_UNITS:
        def take(m: re.Match) -> str:
            number = Decimal(m[1].replace(",", ""))
            value = number * 100_000_000 + Decimal((m[2] or "0").replace(",", "")) * 10_000 if unit is None else number * unit
            if value >= 1000:
                found.add(int(value))
            return " "
        rest = re.sub(pattern, take, rest)
    return found


APPROX_RATIO = 0.05  # 설명에 어림해 적은 금액으로 보는 범위


def _stated_amount_conflict(text: str | None, calcs: list[Calc], ids: list[str], s: Session) -> str | None:
    """모델이 기준상 처리(expected)에 적은 금액이 코드 계산과 어긋나는가.

    설명에는 거래 총액·입력값 같은 다른 금액도 적힌다. 계산 결과·입력·중간 결과·판정 거래의 원장 금액으로 설명되지 않는
    금액이 있고 계산 결과가 설명에 없을 때만 어긋남으로 본다. 배분 항목을 잘못 넣어 설명(88,000,000)과 다른
    금액(132,000,000)이 계산된 경우처럼, 둘 중 하나가 틀렸으니 확정하지 않는다."""
    stated = narrative_amounts(text or "")
    amount = abs(amount_of(calcs) or 0)
    if not stated or not amount or amount in stated:
        return None
    explained = {amount, *(abs(s.seen[i].amount) for i in ids if i in s.seen)}
    for c in calcs:
        explained.add(abs(c.result))
        explained.update(abs(int(v.value)) for v in c.inputs if isinstance(v.value, (int, float)))
        explained.update(abs(st.result) for st in c.steps if st.result is not None)
    orphan = sorted(stated - explained)
    # "약 1,500,000원"처럼 계산 결과(1,435,345)를 어림해 적은 금액은 어긋남이 아니다 (5% 이내)
    if not orphan or any(abs(v - amount) <= amount * APPROX_RATIO for v in orphan):
        return None
    return (f"기준상 처리(expected)에 적은 금액 {', '.join(f'{v:,}' for v in orphan)}원이 코드 계산 금액 {amount:,}원과 다르고 "
            "계산의 입력·중간 결과에도 없음. 원문 값으로 어느 쪽이 맞는지 다시 판단해, 계산의 항목·순서(예: 배분할 항목)를 "
            "고치거나 설명을 계산과 같은 금액으로 고칠 것")


def _amount_note(summary: str, calcs: list[Calc], amount_error: str | None) -> str:
    """설명의 금액은 모델이 쓴 값이다. 코드 계산과 다르거나 금액이 미확정이면 그렇다고 적는다."""
    written = narrative_amounts(summary)
    if not written:
        return ""
    if amount_error or not calcs:
        return " [금액 미확정: 설명에 적힌 금액은 검증되지 않음]"
    amount = amount_of(calcs)
    if amount is not None and abs(amount) not in written:
        return f" [코드 계산 금액 {abs(amount):,}원: 설명에 적힌 금액과 다름, 설명의 금액은 검증되지 않음]"
    return ""


UNRECORDED = {"completeness"}  # 평가 대상 원채권의 존재는 충당금 기장을 뜻하지 않는다.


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
    # 판정 검증은 통과했고 금액 계산을 따로 물을 오류 판정 (판정 번호·원래 답·검증한 인용·계정 근거 등)
    pending: dict[str, Any] | None = None


def _literal_token(value: str, text: str) -> bool:
    """계정·전표의 일부 글자만 일치하는 것을 근거로 인정하지 않는다."""
    value = re.sub(r"\s+", "", unicodedata.normalize("NFC", value))
    pattern = r"\s*".join(re.escape(c) for c in value)
    return bool(value and re.search(r"(?<![\w-])" + pattern + r"(?![\w-])", unicodedata.normalize("NFC", text)))


def _whole_to_account(account: str, text: str) -> bool:
    """원문이 "수취액 전액 매출"처럼 금액 전부를 그 계정으로 기장했다고 적었는가 (숫자 없이 선택 원장 금액 전체를 가리킴)."""
    value = re.sub(r"\s+", "", unicodedata.normalize("NFC", account))
    pattern = r"\s*".join(re.escape(c) for c in value)
    return bool(value and re.search(r"전액\s*" + pattern + r"(?![\w-])", unicodedata.normalize("NFC", text)))


def _entry(item: dict[str, Any], ledger_accounts: list[str] | None = None) -> tuple[JournalEntry | None, str | None]:
    raw = item.get("journal_entry")
    if raw is None:
        return None, ("오류 의심에는 journal_entry로 차변·대변을 분리할 것" if "journal_entry" in item else None)
    debit, credit = _account_name(raw.get("debit") or ""), _account_name(raw.get("credit") or "")
    item["journal_entry"] = {**raw, "debit": debit, "credit": credit}  # 계정명 끝의 금액은 떼고 쓴다
    if debit and debit == credit:
        # 같은 계정을 차변·대변에 적은 분개는 장부를 바꾸지 않는다: 형식이 아니라 판정 내용의 모순이다.
        booked = ", ".join(dict.fromkeys(a for a in ledger_accounts or [] if a)) or "원장에 계정 없음"
        return None, (f"수정 분개의 차변·대변이 같은 계정({debit})이라 장부가 바뀌지 않음. 이는 기준상 처리와 회사 처리가 "
                      f"같은 계정이라는 뜻일 수 있음. 판정 거래의 원장 계정({booked})과 expected의 계정을 다시 대조해 같으면 "
                      "오류를 철회(ok 또는 생략)하고, 원문에 다른 계정으로 기록된 사실이 있으면 그 전표·계정·금액을 인용해 "
                      "그 계정을 되돌리는 분개로 적을 것")
    if any(re.search(r"\d[\d,]*\s*원", a) for a in (debit, credit)):
        return None, "journal_entry의 계정명에 금액을 넣지 말 것 (계정 이름만 적고 금액은 계산 단계에서 정한다)"
    if not debit or not credit or any("/" in a for a in (debit, credit)):
        return None, "journal_entry에는 한 분개의 서로 다른 차변·대변 계정을 각각 적을 것. 복수 분개는 별도 finding으로 분리할 것"
    entry = JournalEntry(debit=debit, credit=credit)
    display = f"{debit} / {credit}"
    if item.get("main_entry") and re.sub(r"\s+", "", item["main_entry"]) != re.sub(r"\s+", "", display):
        return None, "main_entry와 journal_entry가 서로 다른 분개임. 하나의 수정 분개로 일치시킬 것"
    item["main_entry"] = display
    return entry, None


def _account_bases(s: Session, item: dict[str, Any], ids: list[str],
                   shared: list[Quote] | None = None) -> tuple[list[AccountBasis], str | None]:
    """계정별 출처를 검증한다. 다른 계정들을 하나의 문자열·인용으로 강제하지 않는다.

    shared: 같은 답에서 같은 거래를 다룬 다른 판정의 검증된 인용 (주 판정이 인용한 전표 행을 부수 판정의 계정 근거로 쓴다)."""
    if "recorded_accounts" in item:
        names = list(dict.fromkeys((a or "").strip() for a in item["recorded_accounts"]))
        if not names and item.get("assertion") == "completeness" and item.get("ledger_check"):
            return [], None
        quotes = [*_quotes(s, item.get("quotes") or []), *(shared or [])]
        out = []
        for account in names:
            if not account or "/" in account:
                return [], "recorded_accounts에는 계정 하나씩 적고, 실제로 기장되지 않은 계정을 만들지 말 것"
            ledger_ids = [i for i in ids if account == (s.seen[i].account_name or "").strip()]
            if ledger_ids:
                out.append(AccountBasis(account=account, basis="ledger", txn_ids=ledger_ids))
                continue
            refs = [q for q in quotes if _literal_token(account, q.text)]
            direct_ids = [i for i in ids if any(_literal_token(i, q.text) for q in refs)]
            scoped = []
            for q in refs:
                own = source_quote(q.text, s.pages[q.file_name], q.page)
                for context in s.unit.accounting_contexts:
                    if (context.file_name != q.file_name or context.line.kind != "accounting_state"
                            or context.txn_ids and not set(ids) <= set(context.txn_ids)):
                        continue
                    span = source_quote(context.line.scope_quote or "", s.pages[q.file_name], None)
                    if not own or not span or not _literal_token(account, span):
                        continue
                    compact_own, compact_span = re.sub(r"\s+", "", own), re.sub(r"\s+", "", span)
                    if compact_own in compact_span or compact_span in compact_own:
                        page = find_quote(span, s.pages[q.file_name], q.page)
                        scoped.append(Quote(file_name=q.file_name, page=page, text=span))
            # 이 묶음의 행만 남긴 공유 문서(마감확인 등)의 행: 인용했거나, 인용하지 않았어도 같은 전표번호와 계정이 함께
            # 적힌 행이면 이 묶음의 기장 근거다 (원장에 계정 열이 없을 때 부수 분개의 계정을 확인하는 길)
            own_rows = [q for q in refs if q.file_name in s.unit_view_files] or _unit_view_rows(s, account, ids)
            if direct_ids:
                out.append(AccountBasis(account=account, basis="document", txn_ids=direct_ids, evidence=refs))
            elif scoped:
                out.append(AccountBasis(account=account, basis="document", evidence=scoped))
            elif own_rows:
                out.append(AccountBasis(account=account, basis="document", evidence=own_rows))
            elif linked := _linked_state_rows(s, account, ids):
                # 1번이 이 거래에 연결한 기장 상태 행에 그 계정이 적혀 있다 (인용하지 않았어도 이 거래의 기장 근거다)
                out.append(AccountBasis(account=account, basis="document", txn_ids=list(ids), evidence=linked))
            elif ids and not any((s.seen[i].account_name or "").strip() for i in ids):
                # 계정 열이 없는 원장: 행 자체가 그 금액의 기장 사실을 입증한다. 계정명은 확인할 수 없다(미확인 표시).
                # 수정 금액이 이 원장 금액에서 나왔는지는 계산 뒤에 확인한다 (_ledger_role_problem).
                out.append(AccountBasis(account=account, basis="ledger_role", txn_ids=list(ids)))
            else:
                return [], (f"기장 계정 {account!r}의 출처를 확인할 수 없음. 실제 원장 계정 또는 "
                            "같은 전표번호·계정의 인용/검증된 계약 범위 행을 사용하고, 미기장이면 completeness와 ledger_check로 검토할 것")
        if not out or set(ids) - {i for b in out for i in b.txn_ids} and not any(not b.txn_ids for b in out):
            return [], "판정 거래의 실제 기장 계정 근거가 없음. 미기장 의무에는 completeness와 ledger_check를 사용할 것"
        return out, None
    return [], None  # 이전 응답은 기존 recorded_account/recorded_basis 경로로 검증한다.


def _linked_state_rows(s: Session, account: str, ids: list[str]) -> list[Quote]:
    """1번이 판정 거래 모두에 연결한 기장 상태 행(accounting_state) 중 그 계정명이 그대로 적힌 행."""
    found = []
    for context in s.unit.accounting_contexts:
        line = context.line
        if line.kind != "accounting_state" or not context.txn_ids or not set(ids) <= set(context.txn_ids):
            continue
        pages = s.pages.get(context.file_name)
        if not pages or not line.scope_quote or not _literal_token(account, line.scope_quote):
            continue
        span = source_quote(line.scope_quote, pages, None)
        page = find_quote(span, pages, None) if span else None
        if page is not None:
            found.append(Quote(file_name=context.file_name, page=page, text=span))
    return found


def _unit_view_rows(s: Session, account: str, ids: list[str]) -> list[Quote]:
    """이 묶음의 행만 남긴 공유 문서에서, 판정 거래의 전표번호부터 다음 전표번호 전까지의 구간에 그 계정이 적힌 것."""
    any_id = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(t.txn_id) for t in s.ledger) + r")(?![\w-])")
    found = []
    for name in sorted(s.unit_view_files):
        for page, text in s.pages.get(name, {}).items():
            marks = list(any_id.finditer(text))
            for k, m in enumerate(marks):
                if m.group() not in ids:
                    continue
                block = text[m.start():marks[k + 1].start() if k + 1 < len(marks) else len(text)].strip()
                if _literal_token(account, block):
                    found.append(Quote(file_name=name, page=page, text=block[:400]))
    return found


def _ledger_role_problem(s: Session, bases: list[AccountBasis], calcs: list[Calc]) -> str | None:
    """계정 열이 없는 원장 행으로 인정한 계정은 그 행의 금액에서 나온 분개에만 쓴다.

    원장이 입증하는 것은 그 행의 금액이 기장됐다는 사실이다. 원가 복구·충당금처럼 원장 금액이 아닌 분개의 상대 계정은
    문서 근거(기장 상태 행·전표 인용)가 있어야 한다."""
    role = [b for b in bases if b.basis == "ledger_role"]
    if not role or not calcs:
        return None
    used = {(i.source, float(i.value)) for c in calcs for i in c.inputs if isinstance(i.value, (int, float))}
    if any((f"원장 {t}", float(s.seen[t].amount)) in used for b in role for t in b.txn_ids):
        return None
    names = ", ".join(dict.fromkeys(b.account for b in role))
    return (f"원장에 계정 정보가 없어 {names}의 기장은 원장 행의 금액으로만 확인할 수 있는데, 이 분개 금액은 그 원장 금액에서 "
            "나오지 않음. 그 계정의 기장액·전표가 적힌 원문 행을 인용하고, 기장되지 않았다면 completeness와 ledger_check로 검토할 것")


def _classification_direction(s: Session, item: dict[str, Any], ids: list[str]) -> str | None:
    """비용원장 전액 재분류는 기존 비용·취득 계정을 되돌리는 방향이어야 한다."""
    if item.get("assertion") != "classification" or not ids:
        return None
    if (item.get("calc") or {}).get("type") != "full" and item.get("entry_scope") != "entire_selected_ledger_amount":
        return None
    rows = [s.seen[i] for i in ids]
    accounts = {(t.account_name or "").strip() for t in rows}
    if len(accounts) != 1 or not all(t.ledger == "AP" for t in rows):
        return None
    original = next(iter(accounts))
    if not original or item.get("recorded_account") != original:
        return None  # 문서가 별도 장부의 다른 계정을 입증하는 경우 그 기록을 따로 검토한다.
    positive, negative = all(t.amount > 0 for t in rows), all(t.amount < 0 for t in rows)
    sides = [(part or "").strip() for part in (item.get("main_entry") or "").split("/")]
    if len(sides) != 2 or not (positive or negative):
        return None
    wrong, reverse = (sides[0], sides[1]) if positive else (sides[1], sides[0])
    if wrong == original and reverse != original:
        return ("전액 재분류 분개가 원장의 기존 계정을 되돌리지 않고 같은 방향으로 더 기록함. "
                "원래 계정과 recorded, expected, main_entry를 대조할 것. 이미 기준에 맞게 기록됐다면 오류를 철회하고, "
                "다른 장부의 별도 오류라면 해당 원문 계정·기장액을 직접 입증할 것")
    return None


ACCOUNT_AMOUNT = re.compile(r"\s*[(（]?\s*\d[\d,]*\s*원\s*[)）]?\s*$")


def _account_name(value: str) -> str:
    """계정명 끝에 붙여 쓴 금액("매출 180,000,000원", "매출(180,000,000원)")을 뗀다. 금액은 계산 단계가 정한다."""
    value = (value or "").strip()
    bare = ACCOUNT_AMOUNT.sub("", value).strip()
    return bare or value


def _entry_key(raw: dict[str, Any] | None) -> tuple[str, str] | None:
    if not raw:
        return None
    debit, credit = (re.sub(r"\s+", "", _account_name(raw.get("debit") or "")),
                     re.sub(r"\s+", "", _account_name(raw.get("credit") or "")))
    return (debit, credit) if debit and credit else None


def _missing_entries(item: dict[str, Any], proposed: set[tuple[str, str]]) -> list[str]:
    """에이전트가 필요하다고 밝힌 분개 중, 같은 답의 어느 오류 판정에도 없는 것 (분개 판단은 에이전트, 대조만 코드)."""
    own = _entry_key(item.get("journal_entry"))
    return [f"{e['debit']} / {e['credit']}" for e in item.get("required_entries") or []
            if (key := _entry_key(e)) and key != own and key not in proposed]


PREMISE, EVIDENCE = "premise", "evidence"  # 판정 쪽 신호의 종류: 오류 자체가 의심됨 / 근거 인용 보강이 필요함
NOVALUE = "novalue"  # 금액을 정할 값이 없다고 답함: 오류가 아니라는 뜻이 아니다 (자료 부족이거나 회계사가 금액을 정함)
CALC_NONE_SPLIT = ("calc none. 원문 값으로 계산할 수 있으면 계산 종류 또는 steps를 선택할 것. "
                   "금액을 정할 값이 원문에 정말 없으면 none을 유지할 것 (회계사가 금액을 정한다)")


PREPAID = "선급비용"
PREPAID_NOTE = ("계산: 선급비용으로 옮기는 금액은 결산일 후 기간(아직 제공받지 않은 기간)의 몫이다. 원장 금액 전체를 그대로 쓰지 말고 "
                "prorate(그 대가가 덮는 원문 제공 기간 period_from·period_to)로 계산할 것. 제공 기간이 모두 결산일 후면 결과가 전액이고, "
                "모두 결산일까지면 결과가 0이다")


def _uses_prorate(recipe: dict[str, Any]) -> bool:
    return recipe.get("type") == "prorate" or any((st or {}).get("op") == "prorate" for st in recipe.get("steps") or [])


def _check_calc(s: Session, item: dict[str, Any], ids: list[str], quotes: list[Quote], bases: list[AccountBasis],
                entry: JournalEntry | None, last: bool,
                split: bool = False) -> tuple[list[Calc], list[Quote], list[str], str | None, tuple[str, str] | None]:
    """오류 판정 하나의 금액 계산을 코드로 확인한다 → (금액식, 값 출처 행, 문제, 최종 전제가 거짓인 이유, 판정 쪽 신호).

    판정 쪽 신호: 전제 불성립(고칠 금액 없음·기준 미달)이나 계정 근거와 금액이 맞지 않는 문제. 계산만 고쳐 풀리지 않으면 판정을 다시 묻는다.

    판정(계정 근거·분개·인용)은 이미 확인됐다. split이면 계산만 따로 물은 답이라, 판정을 바꾸라는 안내 대신 계산만 고치게 한다."""
    problems: list[str] = []
    calcs: list[Calc] = []
    final_premise = signal = None
    # 값 출처 행은 계산 입력의 출처 범위를 넓히는 보조다. 금액식이 출처를 모두 확인하고 통과하면 쓰지 않은 행의 문제는 따지지 않는다
    value_rows, value_problems = _value_sources(s, item.get("value_sources") or [], ids)
    if (item["assertion"] == "accuracy" and (item.get("calc") or {}).get("type") == "amount_diff"
            and (found := _amounts_in_evidence(s, ids))):
        problems.append(f"원장 금액이 그 거래에 이어진 증빙 원문에 있음 ({found})")
    account = (item.get("recorded_account") or "").strip()
    accounts = [b.account for b in bases] or [part.strip() for part in account.split("/") if part.strip()]
    if split and item["assertion"] in UNRECORDED and (item.get("calc") or {}).get("type") == "full":
        # 계산만 따로 물으면 이미 기장된 거래 전액을 누락액으로 고르는 일이 있다 (계약 단위 누락에 계약 거래 전체가 걸린다)
        problems.append("계산: 완전성(원장에 없음) 오류의 금액은 원장에 없는 금액이다. full은 이미 기장된 거래의 금액이므로 쓸 수 없음. "
                        "누락된 의무의 금액을 source_amount·rate_of·incentive·steps 등 원문 값으로 계산할 것")
    elif (item.get("calc") or {}).get("type") == "none":  # 정해진 계산 종류가 없다고 답함: 회계사가 금액을 정함
        if split:  # 정해진 계산으로 금액을 정할 수 없다: 금액 근거가 없는 판정일 수 있다 (판정 쪽 신호)
            signal = (NOVALUE, "정해진 계산 종류로 금액을 정할 수 없다고 답함. 금액을 정할 원문 값이 없으면 오류가 아니라 insufficient로 낼 것. "
                      "기준상 금액과 회사 기장액 사이에 바로잡을 차이가 없으면 오류가 아니므로 철회할 것")
        problems.append("정해진 계산 종류로 금액을 정할 수 없다고 답함" if last else CALC_NONE_SPLIT if split else
                        "calc none. 원문 값으로 계산할 수 있으면 계산 종류 또는 steps를 선택하고, 값이 없으면 insufficient로 낼 것. "
                        "결산일 기준으로 기준상 금액과 회사 기장액 사이에 바로잡을 차이가 없으면 오류가 아니므로 철회할 것")
    else:
        try:
            s.scope = _scope(s, [*quotes, *value_rows], ids)
            if ((item.get("calc") or {}).get("type") == "full" and accounts
                    and not all(account == (s.seen[i].account_name or "").strip() for i in ids)):
                total = sum(s.seen[i].amount for i in ids)
                # 계산 단계에서 옮긴 값 출처 행도 계정·금액 근거로 본다 (판정의 인용은 그 단계에서 바꿀 수 없다)
                proved = (all(b.basis in {"ledger", "ledger_role"} or any(_literal_token(b.account, q.text) and (has_value(q.text, total)
                                                                     or _whole_to_account(b.account, q.text))
                              for q in [*b.evidence, *value_rows]) for b in bases) if bases else
                          any(all(_literal_token(a, q.text) for a in accounts) and has_value(q.text, total)
                              for q in [*quotes, *value_rows]))
                if not proved:
                    raise EvidenceSignal("full은 선택 원장의 금액이다. 다른 계정의 원문 분개 금액을 바로잡는 경우 그 계정·금액을 인용하고 source_amount 또는 측정 계산을 사용할 것")
            documented = [b for b in bases if b.basis != "ledger_role"]  # 원장 행 근거는 계산 뒤에 따로 본다
            if documented and (item.get("calc") or {}).get("type") == "source_amount":
                value = _num(item["calc"].get("source_amount"), [])
                if not value.is_integer() or not any(has_value(q.text, int(value)) for b in documented for q in b.evidence):
                    raise ValueError("source_amount는 해당 기장 계정의 근거 인용에 있는 금액이어야 함")
            recipe = item.get("calc") or {}
            if recipe.get("type") == "steps" and not recipe.get("txn_ids"):
                # steps에서 #1을 거래 합계로 쓴 답을 바로잡을 때 쓸 판정 거래 (calc_steps의 _with_implicit_total)
                recipe = {**recipe, "txn_ids": ids}
            if entry and accounts and re.sub(r"\s+", "", entry.credit) in {re.sub(r"\s+", "", a) for a in accounts} \
                    and re.sub(r"\s+", "", entry.debit) not in {re.sub(r"\s+", "", a) for a in accounts}:
                recipe = {**recipe, "_reverses_booked": True}  # 기장 계정을 대변으로 되돌리는 분개 (과다 기장 수정)
            if entry and PREPAID in re.sub(r"\s+", "", entry.debit) and not _uses_prorate(recipe):
                # 선급비용은 기간이 지나며 비용이 되는 선급분이다: 금액은 언제나 결산일 후 기간의 몫 (원장 전액이 아니다)
                raise ValueError(PREPAID_NOTE)
            calcs = run_calc(s, recipe)
            if role_problem := _ledger_role_problem(s, bases, calcs):
                raise EvidenceSignal(role_problem)
            amount = amount_of(calcs)
            if not amount:
                raise JudgmentSignal(f"계산 결과가 0 — {NOT_AN_ERROR}. 원문 기간·조건과 결산일을 다시 대조할 것")
            total = sum(s.seen[i].amount for i in ids)
            if (item.get("entry_scope") == "entire_selected_ledger_amount"
                    and item["calc"].get("type") == "steps" and abs(amount) != abs(total)):
                raise ValueError("주 분개의 범위는 원장 전액인데 계산은 다른 금액임. 전액 재분류와 후속 상각·평가 분개는 별도 판정·계산으로 분리할 것")
            # 원장에 없는 금액(완전성)·추정 측정이 아니면 수정 금액은 판정한 거래 금액 안이다
            measured_steps = (item["calc"].get("type") == "steps"
                              and item.get("entry_scope") == "measurement"
                              and any(c.op in ESTIMATES for c in calcs))
            if (item["assertion"] != "completeness" and item["calc"].get("type") not in ESTIMATES
                    and not measured_steps and abs(amount) > abs(total)):
                raise ValueError(f"수정 금액 {amount:,}이 판정한 거래 금액 합계 {total:,}보다 큼 (계산 종류·값을 확인할 것)")
            if conflict := _stated_amount_conflict(item.get("expected"), calcs, ids, s):
                raise ValueError(conflict)
            value_problems = []
        except ValueError as exc:  # 전제 거짓(PremiseFailed) 포함
            s.scope = None
            calcs = []
            final_premise = str(exc) if isinstance(exc, FinalPremiseFailed) else None
            signal = ((EVIDENCE if isinstance(exc, EvidenceSignal) else PREMISE, str(exc))
                      if isinstance(exc, (PremiseFailed, JudgmentSignal)) else None)
            problems.append(f"계산: {exc}")
    s.scope = None
    return calcs, value_rows, [*value_problems, *problems], final_premise, signal


def check_answer(s: Session, raw: dict[str, Any], last: bool,
                 show_rows: int = 20) -> tuple[list[Checked], list[str], list[str]]:
    """답 전체를 코드로 확인한다. → (통과한 판정, 다시 물을 이유, 버린 판정 기록).

    마지막 시도(last)에서는 다시 묻지 않는다: 인용이 없거나 묶음 밖인 판정은 버리고,
    코드 검증(원장 확인·증빙 행·금액식·전제)을 끝까지 통과하지 못한 오류 의심은 회계사 확인(검토 필요)으로 둔다.
    """
    unit_ids = {t.txn_id for t in s.unit.txns}
    out: list[Checked] = []
    errors: list[str] = []
    proposed = {key for f in raw.get("findings") or [] if f.get("status") == "issue"
                and (key := _entry_key(f.get("journal_entry")))}
    # 판정마다 원문에서 찾은 인용 (같은 거래를 다룬 다른 판정의 계정 근거로도 쓴다)
    verified = [(set(f.get("txn_ids") or []), _quotes(s, f.get("quotes") or [])) for f in raw.get("findings") or []]
    missing = sorted(unit_ids - set(raw.get("reviewed_txn_ids") or []))
    if missing:
        errors.append(f"reviewed_txn_ids에 빠진 거래: {missing[:10]} (묶음의 모든 거래를 검토해야 함)")
    for n, item in enumerate(raw.get("findings") or [], start=1):
        item = dict(item)  # 재질문용 원래 응답은 변경하지 않는다.
        s.scope = None
        ids = list(dict.fromkeys(item.get("txn_ids") or []))
        contract_scope = not ids and item.get("assertion") == "completeness" and bool(s.unit.contract_no)
        if contract_scope:
            # 누락 전표를 만들지 않는다. 계약의 기존 실거래를 검토 범위로 사용하고 계약 단위 쟁점임을 명시한다.
            ids = [t.txn_id for t in s.unit.txns]
        if not ids or not set(ids) <= unit_ids:
            errors.append(f"판정 {n}: 거래 {sorted(set(ids) - unit_ids) or '없음'}은 이 묶음에 없음")
            continue
        s.source_ids = set(ids)
        quotes = _quotes(s, item.get("quotes") or [])
        if not quotes:
            errors.append(f"판정 {n}: 원문에서 찾은 근거 인용이 없음 (원문 구절을 그대로 옮길 것)")
            continue
        status, need = item["status"], (item.get("missing_item") or "").strip()
        if item.get("condition_assessment") == "violated" and item.get("condition_evidence") == "absence_of_record":
            # 충족 기록이 보이지 않는다는 것만으로는 결산일 기준 미충족이 입증되지 않는다 (원래 응답은 그대로 둔다).
            item["condition_assessment"] = "unknown"
        if status in {"issue", "judgment"} and (item.get("condition_assessment") == "unknown"
                                               or item.get("assertion") == "disclosure"):
            if not last:
                errors.append(f"판정 {n}: 조건 사실이 미확정이거나 주석 자료 없이 공시를 판단함. "
                              "decisive_fact와 missing_item을 적어 insufficient로 낼 것")
                continue
            status = item["status"] = "insufficient"
            need = item["missing_item"] = need or ("의무의 성립 여부와 관련 주석 자료" if item.get("assertion") == "disclosure"
                                                  else "계약 조건 충족 여부를 확인할 자료")
            item["decisive_fact"] = item.get("decisive_fact") or "결산일까지 계약상 인식 조건이 충족됐는지 확인되면 오류 여부를 판단할 수 있음"
        duplicate = item.get("occurrence_basis") == "duplicate_underlying_event"
        shared = (item.get("shared_event_id") or "").strip()
        grounded_shared = bool(shared and shared not in unit_ids and _event_identifier(shared, [s.seen[i] for i in ids if i in s.seen]) and (
            any(_literal_token(shared, q.text) and all(_literal_token(i, q.text) for i in ids) for q in quotes)
            or all(any(_literal_token(shared, b) for b in _voucher_blocks(s, i)) for i in ids)))
        if status != "ok" and duplicate and not grounded_shared and _separate_performance(s, ids):
            problem = "각 전표에 서로 다른 완료·수령일의 별도 이행 명세가 있음. 같은 월·금액과 일반 계약조항만으로 중복 또는 자료 부족을 만들 수 없음. 동일 기초 작업을 가리키는 원문 식별자·직접 반대 사실이 없으면 이 중복 의심을 철회할 것"
            if not last:
                errors.append(f"판정 {n}: {problem}")
            else:
                errors.append(f"판정 {n}: 별개 이행이 확인되고 중복의 기초 사실이 없어 중복 의심 제외")
            continue
        if (status == "insufficient" and item.get("assertion") == "occurrence"
                and item.get("occurrence_basis") == "missing_performance_fact" and _separate_performance(s, ids)):
            # 여러 전표를 비교하는 이행 의심에서, 코드가 전표마다 원장 금액·거래일과 같은 별도 완료·수령 기록을 확인했다.
            # 중복 의심(duplicate_underlying_event)과 같은 경계: 다시 물어도 유지하면 확인된 사실과 맞지 않아 제외한다.
            if not last:
                errors.append(f"판정 {n}: 각 전표의 별도 실제 이행·완료일이 원문에 있음. 단순히 별도 작업번호가 없다는 이유로 보류하지 말 것. 계약상 아직 미충족한 인수·검수 조건이 실제로 있다면 해당 조항과 그 미충족 사실을 인용하고, 없으면 이 의심을 철회할 것")
            else:
                errors.append(f"판정 {n}: 전표마다 별도 이행·완료일이 확인되고 반대 사실이 없어 이행 자료 부족 제외")
            continue
        calcs: list[Calc] = []
        amount_error = None
        pending = None
        entry, bases = None, []
        value_rows: list[Quote] = []
        if status == "issue":
            entry, entry_problem = _entry(item, [(s.seen[i].account_name or "").strip() for i in ids])
            siblings = [q for k, (other, found) in enumerate(verified, start=1) if k != n and other & set(ids) for q in found]
            bases, basis_problem = _account_bases(s, item, ids, siblings)
            if bases and not item.get("recorded_account"):
                primary = next((b for b in bases if all(b.account == (s.seen[i].account_name or "").strip()
                                                       for i in ids)), bases[0])
                item["recorded_account"], item["recorded_basis"] = primary.account, primary.basis
            # 서로 독립인 검사는 모두 모아 한 번에 돌려준다 (첫 문제만 알리면 재질문 한 번으로 다 고칠 수 없다).
            problems = [p for p in (entry_problem, basis_problem) if p]
            expected, recorded = (item.get("expected") or "").strip(), (item.get("recorded") or "").strip()
            account = (item.get("recorded_account") or "").strip()
            basis = item.get("recorded_basis")
            # 보조원장에는 상대계정만 있을 수 있다. 같은 전표의 원문 분개가 계정을 직접 입증하면 인정한다.
            accounts = [b.account for b in bases] or [part.strip() for part in account.split("/") if part.strip()]
            journal_proof = bool(accounts) and all(any(
                _literal_token(i, q.text) and all(_literal_token(a, q.text) for a in accounts)
                for q in quotes) for i in ids)
            if item.get("treatment_relation") in {"same", "unknown"}:
                problems.append(SAME_TREATMENT)
            if item.get("condition_assessment") == "unknown":
                problems.append("판정 조건의 충족 여부가 unknown이면 오류로 확정할 수 없음. 결정적 사실과 필요한 자료를 적어 insufficient로 낼 것")
            if basis_problem:
                pass  # 계정 출처 문제는 위에서 이미 알렸다
            elif not bases and basis == "ledger" and not journal_proof and (not account or any(
                    account != (s.seen[i].account_name or "").strip() for i in ids)):
                actual = {i:s.seen[i].account_name for i in ids}
                problems.append(f"recorded_account가 원장 계정 {actual}와 다르고 같은 전표의 원문 분개 인용도 없음. "
                                "보조원장 외 계정을 근거로 삼으면 전표번호와 해당 계정이 함께 적힌 원문을 인용하고 recorded_basis=document로 구분할 것")
            elif not bases and basis == "document" and (not accounts or not any(all(_literal_token(a, q.text) for a in accounts) for q in quotes)):
                problems.append("문서상 기장 계정(recorded_account)이 근거 인용에 없음. 계정과 금액의 관계를 그대로 인용할 것")
            if item["assertion"] == "disclosure":
                problems.append("표시·공시는 주석 자료가 없어 오류로 확정할 수 없음. insufficient로 낼 것")
            if not expected or not recorded:
                problems.append("오류 의심에는 expected(기준상 처리)와 recorded(회사가 한 처리)가 필요함")
            if not entry_problem and not (item.get("main_entry") or "").strip():
                problems.append("오류 의심에는 main_entry(바로잡는 주 분개: 차변 계정 / 대변 계정)가 필요함. "
                                "바로잡을 분개가 없으면 오류가 아니므로 findings에서 뺄 것")
            if not entry_problem and (direction_problem := _classification_direction(s, item, ids)):
                problems.append(direction_problem)
            if item["assertion"] in UNRECORDED and not item.get("ledger_check"):
                problems.append("원장에 없다는 판정(완전성)에는 ledger_check(이미 있다면 맞을 원장 조건)가 필요함")
            # 원문·원장이 판정과 맞지 않는다는 반증 (하나만 보여 줘도 충분하다)
            if (item["assertion"] == "occurrence" and not grounded_shared
                    and item.get("occurrence_basis") != "contradictory_performance"
                    and s.row_check and (rows := _own_rows(s, ids))):
                problems.append(f"이 거래의 증빙 행이 원문에 있음. 그 행을 다시 읽고 판단할 것 → {rows}")
            elif (item["assertion"] == "occurrence" and not grounded_shared
                    and item.get("occurrence_basis") != "contradictory_performance" and (found := _id_rows(s, ids))):
                problems.append(f"판정한 거래마다 그 전표번호가 적힌 증빙 행이 있음 ({found})")
            elif item["assertion"] in UNRECORDED and (query := item.get("ledger_check")) and (hits := search_ledger(query, s.ledger)):
                shown = json.dumps(search_result(hits, show_rows), ensure_ascii=False)[:600]
                own = {t.txn_id for t in s.unit.txns}
                narrowing = ("memo_contains", "item_contains", "account_contains", "amount_min", "amount_max", "quantity")
                if all(t.txn_id in own for t in hits) and not any(query.get(k) not in (None, "") for k in narrowing):
                    # 거래처·계약번호만으로 찾으면 장려금의 기준 매출처럼 이 묶음의 거래가 그대로 걸린다. 그것은 누락된 기장의
                    # 반증이 아니므로, 누락된 기장 자체를 가리키는 조건으로 좁히라고 알려 준다.
                    problems.append(f"원장 확인 조건이 이 묶음의 거래 {len(hits)}건(계산의 기준 거래 등)을 그대로 잡음 → {shown}. "
                                    "ledger_check는 '이미 기장됐다면 있을 그 기장'만 가리켜야 함. 거래처·계약번호에 더해 누락된 기장의 "
                                    "적요(memo_contains, 예: 장려금)·계정(account_contains)·금액 범위를 넣어 좁힐 것")
                else:
                    problems.append(f"원장 확인 조건에 맞는 거래가 있음 → {shown}")
            combined = "calc" in item  # 판정과 계산을 함께 낸 답(ANSWER_SCHEMA)은 계산도 지금 함께 검증한다
            final_premise = None  # 최종 결론의 전제가 거짓이라고 코드가 확인한 이유
            if combined:
                calcs, value_rows, calc_problems, final_premise, _ = _check_calc(s, item, ids, quotes, bases, entry, last)
                problems += calc_problems
            if problems and not last:
                errors.append(f"판정 {n}: " + " / ".join(problems))
                continue
            if not combined and (not problems or problems == [SAME_TREATMENT]):
                # 판정 검증 통과: 금액은 계산 단계에서 따로 묻는다. 같은 처리라고 끝까지 답한 판정은 코드 계산이
                # 차이 없음을 확인할 때만 적정으로 닫고, 아니면 회계사 확인으로 둔다 (함께 낸 답과 같은 규칙).
                pending = {"n": n, "item": item, "ids": ids, "quotes": quotes, "bases": bases, "entry": entry,
                           "same_only": bool(problems)}
                problems = []
            elif (combined and last and problems and item.get("treatment_relation") == "same"
                    and (item.get("calc") or {}).get("type") != "none" and final_premise
                    and set(problems) == {SAME_TREATMENT, f"계산: {final_premise}"}):
                # 모델의 사실 판단(같은 처리)과 출처를 확인한 코드의 최종 계산(차이 없음)이 일치하고 상태만 오류다.
                # 다른 검증 문제가 하나라도 있으면 이 경로가 아니다 (회계사 확인 유지).
                status = "ok"
                problems, entry, calcs = [], None, []
                item["main_entry"] = None
                item["summary"] = f"[적정·코드 확인] {item.get('summary') or ''} (코드 계산: {final_premise})"
                errors.append(f"판정 {n}: 모델 판단(같은 처리)과 코드 계산(차이 없음)이 일치해 적정으로 종결 — {final_premise}")
            if problems:
                amount_error = " / ".join(problems)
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
        summary = _summary(item, status)
        if status == "issue":
            if pending is not None:
                pending["note_at"] = len(summary)  # 금액 메모는 계산 단계 뒤에 이 자리에 넣는다
            else:
                summary += _amount_note(summary, calcs, amount_error)
            if absent := _missing_entries(item, proposed):
                # 주 분개는 그대로 진행한다. 빠진 분개는 다시 묻고, 끝까지 없으면 표시해 회계사가 금액을 정한다.
                errors.append(f"판정 {n}: required_entries의 {', '.join(absent)}에 해당하는 판정이 없음. "
                              "각 분개를 근거·계산과 함께 별도 finding으로 낼 것" if not last else
                              f"판정 {n}: 필요한 분개 중 {', '.join(absent)}가 판정되지 않음 (회계사 확인)")
                if last:
                    summary += f" [부수 분개 미산정: {', '.join(absent)}]"
        out.append(Checked(Finding(
            finding_id=f"{s.unit.review_id}:F{n}",
            scope="contract" if contract_scope else "transaction",
            assertion=item["assertion"], status=status, txn_ids=ids, summary=summary,
            journal_entry=entry, account_bases=bases, treatment_relation=item.get("treatment_relation"),
            evidence=(evidence := list({(q.file_name, q.page, q.text): q for q in [*quotes, *value_rows]}.values())),
            documents=list(dict.fromkeys(q.file_name for q in evidence)),
            missing_item=need if status == "insufficient" else None,
            judgment_point=point if status == "judgment" else None,
            expected=item.get("expected"), recorded=item.get("recorded"), main_entry=item.get("main_entry"),
            recorded_account=item.get("recorded_account"), recorded_basis=item.get("recorded_basis"),
            condition_assessment=item.get("condition_assessment"), condition_evidence=item.get("condition_evidence"),
            entry_scope=item.get("entry_scope"),
            occurrence_basis=item.get("occurrence_basis"), shared_event_id=item.get("shared_event_id"),
        ), calcs, amount_error, pending))
    s.scope = None
    s.source_ids = None
    if last:
        return out, [], errors
    return out, errors, []


def _adjustment(unit: ReviewUnit, c: Checked, n: int) -> Adjustment:
    f, calcs = c.finding, c.calcs
    if c.amount_error:  # 코드 검증과 엇갈림: 회계사가 판정과 금액을 확인한다
        return Adjustment(calc_id=f"{unit.review_id}:A{n}", review_id=unit.review_id, assertion=f.assertion,
                          finding_id=f.finding_id, journal_entry=f.journal_entry,
                          txn_ids=f.txn_ids, status="review", formula=f"검증 엇갈림: {c.amount_error}",
                          effect=f.summary[:80])
    amount = amount_of(calcs)
    steps = [st for k in calcs for st in k.steps]  # 4번이 다시 계산할 수 있는 단계만 (차감·추정 측정은 없음)
    if steps and steps[-1].result == amount:  # 마지막 단계가 곧 수정 금액일 때만 표시한다
        steps[-1] = steps[-1].model_copy(update={"final": True})
    return Adjustment(
        calc_id=f"{unit.review_id}:A{n}", review_id=unit.review_id, assertion=f.assertion,
        finding_id=f.finding_id, journal_entry=f.journal_entry,
        txn_ids=f.txn_ids, status="done", formula=" → ".join(k.formula for k in calcs),
        inputs=[i for k in calcs for i in k.inputs], amount=amount, steps=steps, effect=f.summary[:80])


def shared_documents(matching: MatchingResult) -> set[str]:
    """둘 이상의 검토 대상(계약 묶음·증빙만 있는 거래)에 쓰이거나 모든 묶음에 공통인 문서."""
    owners: dict[str, set[str]] = {}
    for b in matching.bundles:
        files = [d.file_name for d in [*b.contract_documents, *b.evidence_documents, *b.other_documents]]
        files += [c.file_name for c in b.accounting_contexts]
        for f in files:
            owners.setdefault(f, set()).add(f"계약 {b.contract_no}")
    for m in matching.unbundled:
        for d in m.documents:
            owners.setdefault(d.file_name, set()).add(f"증빙만 {m.txn_id}")
    common = {d.file_name for d in matching.common_documents}
    return common | {f for f, who in owners.items() if len(who) > 1}


def _call_failure(exc: BaseException, width: int = 160) -> str:
    """사람 검토 사유에 남길 호출 실패 요약: 예외 종류와 메시지 앞부분 (원인 진단용)."""
    detail = " ".join(str(exc).split())[:width]
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _refused(exc: BaseException) -> bool:
    """OpenAI가 프롬프트를 정책 위반 의심으로 거절한 400 (code invalid_prompt)."""
    return getattr(exc, "code", None) == "invalid_prompt" or "invalid_prompt" in str(exc)


def _attempt_findings(s: Session, raw: dict[str, Any], width: int = 160) -> list[dict[str, Any]]:
    """시도 기록용 응답 요약. 인용마다 원문에서 확인됐는지 함께 남긴다 (판정에는 쓰지 않는다)."""
    out = []
    for item in raw.get("findings") or []:
        quotes = [{"file": q.get("file"), "page": q.get("page"), "text": (q.get("text") or "")[:width],
                   "found": bool(q.get("file") in s.pages and _quotes(s, [{"file": q.get("file"), "page": q.get("page"),
                                                                           "text": q.get("text") or ""}]))} for q in item.get("quotes") or []]
        out.append({"status": item.get("status"), "assertion": item.get("assertion"),
                    "txn_ids": list(item.get("txn_ids") or [])[:20],
                    "calc": (item.get("calc") or {}).get("type"), "journal_entry": item.get("journal_entry"),
                    "condition": [item.get("condition_assessment"), item.get("condition_evidence")],
                    "quotes": quotes[:8]})
    return out


def _row_markers(txns: list[Transaction]) -> dict[str, str]:
    """표의 행 시작을 알리는 표지 → 그 표지가 가리키는 거래처: 전표번호, 거래처명(법인 표기 제외 포함), 계약번호."""
    marks: dict[str, str] = {}
    for t in txns:
        party = (t.counterparty_name or "").strip()
        for m in (t.txn_id, t.contract_no or "", party, _CORPORATE.sub("", party).strip()):
            if len(m.strip()) >= 2:
                marks.setdefault(m.strip(), party)
    return marks


def _split_rows(text: str, markers: dict[str, str]) -> list[tuple[str | None, list[str]]]:
    """행은 전표번호·거래처명·계약번호로 시작하는 줄부터 다음 행 시작 직전까지. 첫 칸(거래처 None)은 머리글.
    표지 없는 줄은 앞 행에 붙는다 ("새롬전력시스템 / 본사 UPS" 다음 줄의 "본사 UPS 증설 / 당기 추가기록")."""
    keys = sorted(markers, key=len, reverse=True)
    start = re.compile(r"^\s*(?:주식회사\s*|\(주\)\s*|㈜\s*)?(" + "|".join(re.escape(k) for k in keys) + r")(?![\w-])")
    rows: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in text.split("\n"):
        m = start.match(line) if keys else None
        if m:
            rows.append((markers[m.group(1)], [line]))
        else:
            rows[-1][1].append(line)
    return rows


def unit_view(pages: dict[int, str], own: set[str], markers: dict[str, str]) -> dict[int, str] | None:
    """여러 거래처의 행이 섞인 문서에서 이 묶음의 행만 남긴다 (쪽마다 머리글은 남긴다). 나누지 않으면 None.

    문서 전체에 거래처가 둘 이상 나오고 그중 이 묶음의 행이 있을 때만 나눈다 (잘못 잘라 근거를 잃지 않게)."""
    split = {p: _split_rows(text, markers) for p, text in pages.items()}
    parties = {party for rows in split.values() for party, _ in rows[1:]}
    if len(parties) < 2 or not parties & own:
        return None
    return {p: "\n".join("\n".join(lines) for party, lines in rows if party is None or party in own)
            for p, rows in split.items()}


def _ask_retrying(ask: Ask, instructions: str, prompt: str, schema: dict[str, Any], name: str,
                  acfg: dict[str, Any], log: list[ReviewAttempt], stage: str) -> tuple[dict[str, Any], float]:
    """호출 한 번: OpenAI 프롬프트 거절은 잠시 기다려 다시, 그 밖의 실패는 call_retries만큼 다시 보낸다. 끝내 실패하면 올린다."""
    refusals = failures = 0
    while True:
        try:
            return ask(instructions, prompt, schema, name)
        except Exception as exc:  # noqa: BLE001 — 호출한 쪽이 실패를 회계사 확인으로 넘긴다
            log.append(ReviewAttempt(attempt=len(log) + 1, stage=stage, call_error=_call_failure(exc)))
            if _refused(exc):
                refusals += 1
                if refusals <= acfg.get("refusal_retries", 0):
                    time.sleep(acfg.get("refusal_wait_seconds", 0))
                    continue
                raise
            failures += 1
            if not isinstance(exc, BudgetExceeded) and failures <= acfg.get("call_retries", 0):
                continue
            raise


def calc_prompt(base: str, todo: dict[int, Checked], feedback: dict[int, list[str]],
                previous: dict[int, dict[str, Any]]) -> str:
    """금액 계산 질문: 같은 원문·거래 목록 + 확정된 오류 판정 (+ 직전 계산과 검증 실패 이유)."""
    items = []
    for n, c in todo.items():
        p = c.pending or {}
        item = p["item"]
        own = list(dict.fromkeys(item.get("txn_ids") or []))
        # 계약 단위 누락(거래 없음)은 코드가 계약 거래 전체를 검토 범위로 잇는다. 그 거래들을 판정 거래로 보여 주지 않는다
        items.append({"finding": n, "txn_ids": own, **({} if own else {"scope": "계약 전체의 미기장 의무 (대응 거래 없음)"}),
                      "assertion": item["assertion"], "summary": item.get("summary"),
                      "expected": item.get("expected"), "recorded": item.get("recorded"),
                      "journal_entry": item.get("journal_entry"), "recorded_accounts": item.get("recorded_accounts") or [],
                      "entry_scope": item.get("entry_scope"), "required_entries": item.get("required_entries") or [],
                      "quotes": [{"file": q.file_name, "page": q.page, "text": q.text} for q in p["quotes"]]})
    out = (base + "\n\n[금액을 계산할 오류 판정 — 판정은 확정됐다. 판정마다 calcs에 finding 번호로 하나씩 낸다]\n"
           + json.dumps(items, ensure_ascii=False))
    if feedback:
        lines = [f"판정 {n}: 직전 계산 {json.dumps(previous.get(n), ensure_ascii=False)}\n  → 실패 이유: {' / '.join(v)}"
                 for n, v in feedback.items()]
        out += "\n\n[직전 계산이 검증에 실패한 이유 — 판정은 그대로 두고 이 판정들의 계산만 고쳐서 다시 내라]\n" + "\n".join(lines)
    return out


def _finish_calc(c: Checked, calcs: list[Calc], value_rows: list[Quote], amount_error: str | None) -> None:
    """계산 단계의 결과를 판정에 붙인다: 금액식(또는 회계사 확인 이유), 값 출처 행, 설명의 금액 메모."""
    p, f = c.pending or {}, c.finding
    at = p.get("note_at", len(f.summary))
    summary = f.summary[:at] + _amount_note(f.summary[:at], calcs, amount_error) + f.summary[at:]
    evidence = list({(q.file_name, q.page, q.text): q for q in [*f.evidence, *value_rows]}.values())
    c.finding = f.model_copy(update={"summary": summary, "evidence": evidence,
                                     "documents": list(dict.fromkeys(q.file_name for q in evidence))})
    c.calcs, c.amount_error, c.pending = ([] if amount_error else calcs), amount_error, None


def _calc_key(c: Checked) -> str:
    """같은 판정인지 (다시 물은 판정 답에서 앞서 통과한 계산을 다시 쓸 때): 주장·거래·분개."""
    p = c.pending or {}
    item = p.get("item") or {}
    return json.dumps([item.get("assertion"), sorted(p.get("ids") or []), _entry_key(item.get("journal_entry"))],
                      ensure_ascii=False)


def calc_stage(s: Session, checked: list[Checked], cfg: dict[str, Any], ask: Ask, base: str,
               log: list[ReviewAttempt], cache: dict[str, dict[str, Any]] | None = None,
               bounce: bool = False) -> tuple[list[str], dict[int, tuple[str, str]], float, int]:
    """판정 검증을 통과한 오류 판정마다 금액 계산만 묻는다 → (기록, 판정을 다시 물을 이유, 비용, 호출 수).

    판정은 바꾸지 않는다. 계산 검증이 실패한 판정만 이유와 직전 계산을 붙여 calc_retries만큼 다시 묻고,
    끝까지 실패하면 회계사 확인(금액 미확정)으로 둔다. bounce이면, 판정 쪽 신호(전제 불성립·결과 0·계산 불가·
    계정 근거와 금액 불일치)가 나온 판정은 계산을 다시 묻지 않고 판정을 다시 물을 이유로 돌려준다 (판정 재질문은 한 번).
    cache: 앞서 통과한 계산 (같은 판정이 다시 나오면 묻지 않고 그 계산을 먼저 검증한다)."""
    acfg = cfg["agent"]
    cache = cache if cache is not None else {}
    todo = {c.pending["n"]: c for c in checked if c.pending is not None}
    notes: list[str] = []
    back: dict[int, tuple[str, str]] = {}
    usd, calls = 0.0, 0
    retries = acfg.get("calc_retries", 1)
    feedback: dict[int, list[str]] = {}
    previous: dict[int, dict[str, Any]] = {}

    def judge(n: int, c: Checked, r: dict[str, Any] | None, last: bool) -> tuple[list[str], str | None, str | None]:
        """한 판정의 계산 답을 검증하고 결과를 붙인다 → (남은 문제, 최종 전제가 거짓인 이유, 판정 쪽 신호)."""
        p = c.pending
        if r is None:
            return ["이 판정의 calc가 답에 없음 (finding 번호로 하나씩 낼 것)"], None, None
        item = {**p["item"], "calc": r.get("calc"), "value_sources": r.get("value_sources") or []}
        s.source_ids = set(p["ids"])
        try:
            calcs, rows, problems, final_premise, signal = _check_calc(s, item, p["ids"], p["quotes"], p["bases"],
                                                                       p["entry"], last, split=True)
        finally:
            s.source_ids = None
        if not problems and not p["same_only"]:
            cache[_calc_key(c)] = r
            _finish_calc(c, calcs, rows, None)
        return problems, final_premise, signal

    # 앞서 통과한 계산이 있는 판정은 묻기 전에 그 계산으로 먼저 확인한다
    for n, c in list(todo.items()):
        if (r := cache.get(_calc_key(c))) is not None and not c.pending["same_only"]:
            if not judge(n, c, {**r, "finding": n}, False)[0]:
                del todo[n]
    for attempt in range(retries + 1):
        if not todo:
            break
        last = attempt == retries
        try:
            raw, cost = _ask_retrying(ask, cfg["prompts"]["calc"], calc_prompt(base, todo, feedback, previous),
                                      CALC_SCHEMA, "bundle_calc", acfg, log, "calc")
        except Exception as exc:  # noqa: BLE001 — 계산 호출만 실패: 판정은 두고 금액은 회계사가 정한다
            reason = _call_failure(exc)
            for n, c in todo.items():
                _finish_calc(c, [], [], f"금액 계산 호출 실패 ({reason})")
                notes.append(f"판정 {n}: 금액 계산 호출 실패로 회계사 확인으로 넘김 ({reason})")
            return notes, back, usd, calls
        usd, calls = usd + cost, calls + 1
        got: dict[int, dict[str, Any]] = {}
        for r in raw.get("calcs") or []:
            got.setdefault(r.get("finding"), r)
        feedback, previous, said = {}, {}, []
        for n, c in list(todo.items()):
            p, r = c.pending, got.get(n)
            problems, final_premise, signal = judge(n, c, r, last)
            if p["same_only"] and final_premise and problems == [f"계산: {final_premise}"]:
                # 모델의 사실 판단(같은 처리)과 출처를 확인한 코드의 최종 계산(차이 없음)이 일치: 적정으로 닫는다
                c.finding = c.finding.model_copy(update={
                    "status": "ok", "journal_entry": None, "main_entry": None,
                    "summary": f"[적정·코드 확인] {p['item'].get('summary') or ''} (코드 계산: {final_premise})"})
                c.calcs, c.pending = [], None
                said.append(f"판정 {n}: 모델 판단(같은 처리)과 코드 계산(차이 없음)이 일치해 적정으로 종결 — {final_premise}")
            elif p["same_only"] and (not problems or last):
                error = " / ".join([SAME_TREATMENT, *problems])
                _finish_calc(c, [], [], error)
                said.append(f"판정 {n}: 코드 검증과 엇갈려 회계사 확인으로 넘김 — {error}")
            elif not problems:
                pass  # judge가 이미 붙였다
            elif bounce and signal:
                # 판정 쪽 문제: 계산을 고치라고 다시 물으면 억지 금액을 만든다. 판정을 다시 묻는다 (이 판정은 확정하지 않는다)
                kind, why = signal
                item, entry = p["item"], p["item"].get("journal_entry") or {}
                head = (f"판정 {n}({item.get('assertion')}, 거래 {', '.join(p['ids'][:6])}, 분개 "
                        f"{entry.get('debit')} / {entry.get('credit')}): ")
                back[n] = (kind, head + (
                    f"코드가 이 판정의 금액을 원문 값으로 계산·대조한 결과 — {why}. 원문(기준 금액·실적·기장액)을 다시 대조해 "
                    "오류가 아니면 철회하고(ok 또는 생략), 오류가 맞으면 그 금액이 적힌 원문 구절을 quotes에 인용해 유지할 것"
                    if kind != EVIDENCE else
                    f"오류 판단이 아니라 근거의 문제임 — {why}. 판단을 철회하지 말고, 회사가 기장한 계정과 그 금액이 함께 적힌 "
                    "원문 구절(전표·기장 상태 행)을 quotes에 추가하거나 recorded_accounts를 실제 기장 계정과 맞춰 다시 낼 것"))
                said.append(f"판정 {n}: 계산 단계에서 판정 쪽 문제가 나와 판정을 다시 물음 — {why}")
            elif last:
                error = " / ".join(problems)
                _finish_calc(c, [], [], error)
                said.append(f"판정 {n}: 코드 검증과 엇갈려 회계사 확인으로 넘김 — {error}")
            else:
                feedback[n], previous[n] = problems, r
                continue
            del todo[n]
        notes += said
        log.append(ReviewAttempt(attempt=len(log) + 1, stage="calc",
                                 findings=[{"finding": n, "calc": (r.get("calc") or {}).get("type")} for n, r in got.items()],
                                 feedback=[*(f"판정 {n}: {' / '.join(v)}" for n, v in feedback.items()), *said]))
    return notes, back, usd, calls


REOPEN_NOTE = ("다른 판정은 이미 확정됐다. 이 답에서는 위 판정의 거래만 다시 판단해 낸다 "
               "(오류가 아니면 빼고, 그 밖의 판정은 다시 내도 반영하지 않는다).")


def _finding_key(f: Finding) -> tuple[str, tuple[str, ...], tuple[str, str] | None]:
    entry = f.journal_entry
    return f.assertion, tuple(sorted(f.txn_ids)), _entry_key(entry.model_dump() if entry else None)


def _merge_reopened(kept: list[Checked], new: list[Checked], txns: set[str], review_id: str) -> list[Checked]:
    """판정 재질문의 답에서 되돌린 판정의 거래에 대한 판정만 받아, 첫 답에서 유지한 판정에 더한다.

    유지한 판정과 같은 판정(주장·거래·분개)은 다시 받지 않는다. 받은 판정은 번호를 R로 구분한다 (첫 답의 F와 겹치지 않게)."""
    same = {_finding_key(c.finding) for c in kept}
    out = list(kept)
    for c in new:
        if not set(c.finding.txn_ids) & txns or _finding_key(c.finding) in same:
            continue
        k = c.finding.finding_id.rsplit(":F", 1)[-1]
        c.finding = c.finding.model_copy(update={"finding_id": f"{review_id}:R{k}"})
        if c.pending is not None:
            c.pending["n"] = 100 + int(k)
        out.append(c)
    return out


DROPPED_NOTE = "검증 실패 사유(근거 표기)로 다시 물었는데 판정 재질문에서 이유 없이 빠짐 (철회 판정이 아님) — 회계사 확인"


def _keep_silently_dropped(s: Session, earlier: list[dict[str, Any]], final: dict[str, Any] | None,
                           checked: list[Checked], review_id: str) -> tuple[list[Checked], list[str]]:
    """앞선 답의 오류 판정이 재질문 답에서 아무 판정 없이 사라졌으면 적정으로 끝내지 않고 회계사 확인으로 남긴다.

    재질문은 근거 표기(인용·계정 출처 등)를 고치라는 것이지 판단을 바꾸라는 것이 아니다. 같은 거래에 대한 판정이
    마지막 답에 하나라도 있으면(적정·자료 부족 포함) 그 판정을 따른다."""
    covered = {i for f in (final or {}).get("findings") or [] for i in f.get("txn_ids") or []}
    covered |= {i for c in checked for i in c.finding.txn_ids}
    out, notes, seen = list(checked), [], set(covered)
    for raw in reversed(earlier):  # 가장 최근 답부터
        # 기준 처리와 기장이 다르다고(different) 적은 판정만: 같거나(same) 미확정(unknown)이면 철회가 맞는 답일 수 있다
        lost = [f for f in raw.get("findings") or [] if f.get("status") == "issue" and f.get("treatment_relation") == "different"
                and f.get("txn_ids") and not set(f["txn_ids"]) & seen]
        if not lost:
            continue
        again, _, _ = check_answer(s, {**raw, "findings": lost}, True)
        for k, c in enumerate(again, start=1):
            if c.finding.status != "issue" or set(c.finding.txn_ids) & seen:
                continue
            c.finding = c.finding.model_copy(update={"finding_id": f"{review_id}:V{k}"})
            _finish_calc(c, [], [], DROPPED_NOTE)
            seen |= set(c.finding.txn_ids)
            notes.append(f"{c.finding.finding_id}: 앞선 답의 오류 판정이 재질문에서 이유 없이 빠져 회계사 확인으로 남김")
            out.append(c)
    return out, notes


def merge_duplicates(checked: list[Checked]) -> tuple[list[Checked], list[str]]:
    """같은 거래·같은 수정 분개·같은 금액으로 확정된 오류 판정을 하나로 합친다 → (판정, 기록).

    한 거래를 발생·기간귀속·분류처럼 여러 주장으로 잡아 같은 분개가 여러 줄 나오는 일이 있다 (수정은 한 번이면 된다).
    금액이 다르거나 회계사 확인으로 간 판정은 합치지 않는다 (어느 쪽이 맞는지 사람이 본다)."""
    out: list[Checked] = []
    first: dict[tuple, Checked] = {}
    notes: list[str] = []
    for c in checked:
        f = c.finding
        entry = _entry_key(f.journal_entry.model_dump() if f.journal_entry else None)
        amount = amount_of(c.calcs) if c.calcs else None
        if f.status != "issue" or c.amount_error or entry is None or amount is None:
            out.append(c)
            continue
        key = (tuple(sorted(f.txn_ids)), entry, amount)
        if (kept := first.get(key)) is None:
            first[key] = c
            out.append(c)
            continue
        k = kept.finding
        evidence = list({(q.file_name, q.page, q.text): q for q in [*k.evidence, *f.evidence]}.values())
        label = ASSERTION_LABELS.get(f.assertion, f.assertion)
        kept.finding = k.model_copy(update={
            "summary": k.summary + f" [같은 분개로 함께 본 주장: {label}]", "evidence": evidence,
            "documents": list(dict.fromkeys(q.file_name for q in evidence))})
        notes.append(f"{f.finding_id}: {k.finding_id}와 같은 거래·분개·금액({amount:,})이라 하나로 합침 ({label})")
    return out, notes


def review_bundle(unit: ReviewUnit, txns: list[Transaction], matching: MatchingResult, closing: date,
                  cfg: dict[str, Any], ask: Ask, pdf_pages: dict[str, dict[int, str]],
                  docs: list[dict[str, Any]] | None = None,
                  log: list[ReviewAttempt] | None = None) -> tuple[list[Finding], list[Adjustment], str | None,
                                                                    list[str], float, int]:
    """묶음 하나 → (판정, 수정 금액, 사람 검토 사유, 버린 판정 기록, 비용, 호출 수). log를 주면 시도별 기록을 붙인다."""
    log = log if log is not None else []
    acfg = cfg["agent"]
    policy = [d.file_name for d in matching.common_documents if d.file_name in pdf_pages]
    shown = [*unit.contract_files, *unit.evidence_files, *policy]
    pages = {f: pdf_pages[f] for f in shown if f in pdf_pages}
    shared = shared_documents(matching)
    # 여러 거래처가 섞인 공유 문서(월별 명세·마감확인)는 이 묶음의 행만 남겨 보여 준다. 다른 거래처의 같은 월·금액 행과
    # 섞여 중복으로 오해하거나 다른 거래처 행을 근거로 인용하는 일을 막는다. 잘라 낸 문서는 행마다 이 묶음의 것이다.
    markers = _row_markers(txns)
    own = {(t.counterparty_name or "").strip() for t in unit.txns} | set(unit.counterparty_names)
    trimmed = set()
    for f in [f for f in pages if f in shared and f not in policy]:
        if (view := unit_view(pages[f], own, markers)) is not None:
            pages[f] = view
            trimmed.add(f)
    s = Session(unit, txns, closing, pages, seen={t.txn_id: t for t in unit.txns},
                row_check=bool(acfg["occurrence_row_check"]), shared_files=shared - trimmed,
                policy_files=set(policy), unit_view_files=trimmed)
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
    attempts, failures, refusals = 0, 0, 0
    answered: dict[str, Any] | None = None  # 코드 검증까지 받은 직전 답
    bounced = False  # 계산 단계가 판정을 다시 물었는지 (한 번만)
    kept: list[Checked] = []
    held: list[Checked] = []
    held_kind: dict[str, str] = {}
    reopened_txns: set[str] = set()
    calc_cache: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    earlier: list[dict[str, Any]] = []  # 검증 실패로 다시 물은 답들 (재질문에서 말없이 빠진 오류 판정 확인용)
    while True:
        while True:
            prompt = head
            if extra:
                prompt += "\n\n[요청한 문서 원문]\n" + "\n\n".join(
                    f"### {f}\n{_doc_text(pdf_pages[f], cfg['max_document_chars'])}" for f in extra)
            if errors:
                prompt += "\n\n[이전 답이 검증에 실패한 이유 — 고쳐서 답 전체를 다시 내라]\n" + "\n".join(errors)
            try:
                raw, cost = ask(cfg["prompts"]["bundle"], prompt, JUDGE_SCHEMA, "bundle_review")
            except Exception as exc:  # noqa: BLE001 — 한 묶음이 실패해도 나머지는 계속, 실패한 묶음은 사람에게
                reason = _call_failure(exc)
                log.append(ReviewAttempt(attempt=len(log) + 1, call_error=reason))
                if _refused(exc):
                    # OpenAI 프롬프트 검사가 거절(invalid_prompt). 같은 요청도 다시 보내면 대개 통과한다
                    refusals += 1
                    if refusals <= acfg.get("refusal_retries", 0):
                        # 거절은 짧은 시간에 몰려 온다 (같은 프롬프트가 연달아 거절됐다가 잠시 뒤 통과). 곧바로 다시 보내면
                        # 같은 구간에 또 걸리므로 잠시 기다렸다 보낸다
                        time.sleep(acfg.get("refusal_wait_seconds", 0))
                        continue
                    reason = f"OpenAI 프롬프트 검사 거절, 판단 아님 ({refusals}회 연속) — {reason}"
                if answered is not None:
                    # 재질문 호출만 실패했다: 이미 받은 답을 버리지 않고 마지막 시도로 검증한다
                    # (검증을 통과하지 못한 오류 의심은 기존 규칙대로 회계사 확인).
                    checked, _, last_notes = check_answer(s, answered, True, acfg["search_show_rows"])
                    dropped = [*last_notes, f"재질문 호출 실패로 직전 답을 최종 검증함 ({reason})"]
                    break
                failures += 1
                if not isinstance(exc, BudgetExceeded) and not _refused(exc) and failures <= acfg.get("call_retries", 0):
                    continue  # 같은 요청을 한 번 더 보낸다 (일시 오류 재시도는 llm_runtime이 이미 함)
                return [], [], f"묶음 판단 호출 실패 ({reason})", dropped, usd, calls
            usd, calls = usd + cost, calls + 1
            wanted = [f for f in raw.get("need_documents") or [] if f in pdf_pages and f not in s.pages]
            if wanted and not opened:  # 요청한 문서는 한 번만 붙여 다시 묻는다
                log.append(ReviewAttempt(attempt=len(log) + 1, findings=_attempt_findings(s, raw),
                                         need_documents=wanted[:acfg["max_extra_documents"]]))
                opened = True
                extra += wanted[:acfg["max_extra_documents"]]
                s.pages |= {f: pdf_pages[f] for f in extra}
                s.block_cache.clear()
                continue
            last = attempts >= acfg["answer_retries"]
            summary = _attempt_findings(s, raw)  # 검증 전에 요약한다 (검증이 증빙 행을 보여 준 상태를 바꾸기 전)
            checked, errors, dropped = check_answer(s, raw, last, acfg["search_show_rows"])
            log.append(ReviewAttempt(attempt=len(log) + 1, findings=summary, feedback=[*errors, *dropped]))
            if errors and not bounced:
                earlier.append(raw)
            answered = raw
            attempts += 1
            if not errors:
                break
        if earlier and not bounced:
            checked, silent = _keep_silently_dropped(s, earlier, answered, checked, unit.review_id)
            dropped = [*dropped, *silent]
            earlier = []
        if bounced:
            checked = _merge_reopened(kept, checked, reopened_txns, unit.review_id)
            for c in held:
                # 같은 거래에 대한 판정(주장이 바뀌었거나 자료 부족으로 바뀐 것 포함)이 다시 나왔으면 그 판정을 따른다
                if not any(x.finding.status != "ok" and set(x.finding.txn_ids) & set(c.finding.txn_ids) for x in checked):
                    why = ("계산 단계가 계정 근거 보강을 물었는데" if held_kind.get(c.finding.finding_id) == EVIDENCE
                           else "금액을 정할 원문 값이 없다고 답했는데 자료 부족으로 내지 않고")
                    _finish_calc(c, [], [], f"{why} 판정 재질문에서 빠짐 (철회 사유가 아님) — 회계사 확인")
                    notes.append(f"{c.finding.finding_id}: {why} 재질문에서 빠져 회계사 확인으로 남김")
                    checked.append(c)
        base = head + ("\n\n[요청한 문서 원문]\n" + "\n\n".join(
            f"### {f}\n{_doc_text(pdf_pages[f], cfg['max_document_chars'])}" for f in extra) if extra else "")
        calc_notes, back, calc_usd, calc_calls = calc_stage(s, checked, cfg, ask, base, log, calc_cache,
                                                            bounce=not bounced)
        notes, usd, calls = [*notes, *dropped, *calc_notes], usd + calc_usd, calls + calc_calls
        if not back:
            break
        # 계산 단계가 판정 쪽 문제(전제 불성립·계정 근거 불일치)를 확인했다: 그 판정만 한 번 더 묻는다 (마지막 시도로).
        # 다른 판정은 첫 답 그대로 둔다 (재질문에서 다른 판정까지 빠지거나 바뀌지 않게). 앞서 통과한 계산은 calc_cache로 다시 쓴다.
        reopened = {f"{unit.review_id}:F{n}": kind for n, (kind, _) in back.items()}
        kept = [c for c in checked if c.finding.finding_id not in reopened]
        # 근거 보강을 물은 판정은 재질문에서 빠져도 버리지 않는다 (오류 여부가 아니라 근거 문제였다)
        # 금액 값이 없다고 한 판정도 같다: 말없이 빠지면 적정이 아니라 자료 부족일 수 있다
        held = [c for c in checked if reopened.get(c.finding.finding_id) in (EVIDENCE, NOVALUE)]
        held_kind = {c.finding.finding_id: reopened[c.finding.finding_id] for c in held}
        reopened_txns = {i for c in checked if c.finding.finding_id in reopened for i in c.finding.txn_ids}
        bounced, errors, attempts = True, [*(m for _, m in back.values()), REOPEN_NOTE], acfg["answer_retries"]
    checked, merged = merge_duplicates(checked)
    dropped = [*notes, *merged]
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

    logs: list[list[ReviewAttempt]] = [[] for _ in units]

    def one(u: ReviewUnit, log: list[ReviewAttempt]):
        return review_bundle(u, txns, matching, closing, cfg, ask, pdf_pages, docs, log)

    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        out = list(pool.map(one, units, logs))
    t2 = time.perf_counter()
    reviews, adjustments, usd, calls, dropped = [], [], 0.0, 0, 0
    rows = {"유지": 0, "철회": 0}
    for u, log, (findings, adjs, human, notes, cost, n) in zip(units, logs, out, strict=True):
        shown = [x for x in notes if x.startswith(ROW_NOTE)]
        for x in shown:
            rows["유지" if x.endswith("유지") else "철회"] += 1
        usd, calls, dropped = usd + cost, calls + n, dropped + len(notes) - len(shown)
        reviews.append(BundleReview(
            review_id=u.review_id, contract_no=u.contract_no, counterparty_names=u.counterparty_names,
            txn_ids=[t.txn_id for t in u.txns], documents=u.documents, findings=findings, needs_human=human,
            warnings=notes, attempts=log))
        adjustments += adjs
    stats = {"usd": usd, "calls": calls, "dropped": dropped, "occurrence_rows_shown": rows,
             "seconds": {"pdf_text": round(t1 - t0, 1), "bundle_review": round(t2 - t1, 1)}}
    return reviews, adjustments, stats
