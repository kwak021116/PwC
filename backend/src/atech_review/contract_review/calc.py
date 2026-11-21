"""⑤ 계산: 오류 의심마다 수정 금액. LLM을 쓰지 않는다.

금액은 원장에서, 조건 값은 원문 대조를 통과한 조건에서 다시 가져온다 (판정에 적힌 값보다 조건이 우선).
계산 단계(steps)는 4번이 같은 연산으로 다시 계산할 수 있게 적는다. 값이 모자라면 계산 보류(자료요청).
식은 `계산검산` 브랜치의 계산 노드에서 가져왔다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from ..contract_review_schema import (
    TREATMENT_LABELS,
    Adjustment,
    BundleReview,
    CalcInput,
    ContractTerm,
    Finding,
    Step,
)
from ..schema import Transaction


def won(x: float | Decimal) -> int:
    """원 미만 반올림 (0.5는 올림). 4번 재계산과 같은 규칙."""
    return int(Decimal(str(x)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _num(f: Any) -> str:
    return str(int(f)) if isinstance(f, float) and f.is_integer() else str(f)


def ratio(n: int, m: int) -> str:
    return str(Decimal(n) / Decimal(m))


@dataclass
class Draft:
    formula: str = ""
    amount: int | None = None
    inputs: list[CalcInput] = field(default_factory=list)
    breakdown: dict[str, int] = field(default_factory=dict)
    steps: list[Step] = field(default_factory=list)
    missing: str | None = None

    def add(self, name: str, value: Any, source: str) -> Any:
        self.inputs.append(CalcInput(name=name, value=value, source=source))
        return value

    def total(self, name: str, txns: list[Transaction], final: bool = False) -> int:
        result = sum(t.amount for t in txns)
        self.steps.append(Step(name=name, operation="sum_transactions", result=result,
                               txn_ids=[t.txn_id for t in txns], final=final))
        return result

    def product(self, name: str, factors: list[Any], term_ids: list[str] | None = None, final: bool = False) -> int:
        value = Decimal(1)
        for f in factors:
            value *= Decimal(str(f))
        result = won(value)
        self.steps.append(Step(name=name, operation="multiply", inputs={"factors": [_num(f) for f in factors]},
                               result=result, term_ids=term_ids or [], final=final))
        return result


@dataclass
class Context:
    finding: Finding
    txns: dict[str, Transaction]
    terms: dict[str, ContractTerm]
    closing: date
    proration: str = "auto"

    @property
    def values(self) -> dict[str, Any]:
        return self.finding.values

    def rows(self) -> list[Transaction]:
        return [self.txns[i] for i in self.finding.txn_ids]

    def term_ids(self, *names: str) -> list[str]:
        return [s for n in names if (s := self.finding.sources.get(n)) in self.terms]

    def ledger(self, d: Draft) -> int:
        for t in self.rows():
            d.add("원장 금액", t.amount, f"원장 {t.txn_id}")
        return sum(t.amount for t in self.rows())

    def term_field(self, d: Draft, name: str, attr: str) -> Any:
        """values[name]을 그 출처 조건에서 다시 읽는다. 출처가 조건이 아니면(증빙) 판정의 값을 쓴다."""
        src = self.finding.sources.get(name)
        term = self.terms.get(src or "")
        if term is None:
            given = self.values.get(name)
            return d.add(name, given, src or "2번 판정") if given is not None else None
        value = getattr(term, attr)
        value = value.isoformat() if isinstance(value, date) else value
        return d.add(name, value, src) if value is not None else None  # type: ignore[arg-type]


def _iso(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def _month_aligned(a: date, b: date) -> bool:
    return a.day == 1 and (b + timedelta(days=1)).day == 1


def _months(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month + 1


# ── 기간귀속 ─────────────────────────────────────────────────────────
def full(c: Context) -> Draft:
    """조건이 결산일 후 충족: 거래 금액 전액을 다음 해로."""
    d = Draft(formula="거래 금액 전액")
    d.amount = c.ledger(d)
    d.total("이연·취소할 거래 금액", c.rows(), final=True)
    return d


def prorate(c: Context) -> Draft:
    """대가의 기간이 결산일을 넘음: 금액 × 결산일 후 기간 ÷ 전체 기간 (월 초~월말이면 월할, 아니면 일할)."""
    d = Draft()
    amount = c.ledger(d)
    start = _iso(c.term_field(d, "period_from", "period_from"))
    end = _iso(c.term_field(d, "period_to", "period_to"))
    if not start or not end or end < start:
        d.missing = "대가의 전체 기간 (시작·끝)"
        return d
    after = max(start, c.closing + timedelta(days=1))
    if after > end:
        d.formula, d.amount = "기간이 결산일 전에 끝남", 0
        return d
    monthly = c.proration == "month" or (c.proration == "auto" and _month_aligned(start, end))
    if monthly and _month_aligned(after, end):
        n, m = _months(after, end), _months(start, end)
        d.formula = f"{amount:,} × {n}개월 ÷ {m}개월"
    else:
        n, m = (end - after).days + 1, (end - start).days + 1
        d.formula = f"{amount:,} × {n}일 ÷ {m}일"
    d.amount = won(Decimal(amount) * n / m)
    d.add("결산일 후 기간", f"{after}~{end}", "계산")
    d.total("거래 금액", c.rows())
    d.product(f"결산일 후 몫 ({n}/{m})", [amount, ratio(n, m)], c.term_ids("period_from", "period_to"), final=True)
    return d


def progress_excess(c: Context) -> Draft:
    """진행 기준 초과: 결산일까지 기록액 − 계약 총액 × 진행률."""
    d = Draft()
    rows = [t for t in c.rows() if t.date <= c.closing]
    recorded = d.add("결산일까지 기록액", sum(t.amount for t in rows), "원장")
    total = c.term_field(d, "contract_amount", "amount")
    rate = c.values.get("progress_rate")
    if total is None or rate is None:
        d.missing = "계약 총액과 결산일 기준 진행률"
        return d
    d.add("진행률", rate, c.finding.sources.get("progress_rate", "2번 판정"))
    d.total("결산일까지 기록액", rows)
    allowed = d.product("진행률만큼 인식할 금액", [int(total), rate], c.term_ids("contract_amount"))
    d.formula = f"{recorded:,} − {int(total):,} × {float(rate):.4g}"
    d.amount = recorded - allowed
    return d


# ── 완전성 ───────────────────────────────────────────────────────────
def limit_excess(c: Context) -> Draft:
    d = Draft()
    total = c.ledger(d)
    limit = c.term_field(d, "limit", "amount")
    if limit is None:
        d.missing = "계약 한도 금액"
        return d
    d.formula, d.amount = f"{total:,} − 한도 {int(limit):,}", total - int(limit)
    d.total("기간 거래 합계", c.rows())
    return d


def incentive(c: Context) -> Draft:
    d = Draft()
    total = c.ledger(d)
    threshold = c.term_field(d, "threshold", "amount")
    rate = c.term_field(d, "rate", "rate")
    if threshold is None or rate is None:
        d.missing = "장려금 기준금액과 율"
        return d
    base = c.values.get("base", "total")
    basis = total - int(threshold) if base == "excess" else total
    d.formula = f"{'(합계 − 기준)' if base == 'excess' else '합계'} {basis:,} × {float(rate):.4g}"
    d.amount = won(Decimal(basis) * Decimal(str(rate)))
    terms = c.term_ids("threshold", "rate")
    if base == "excess":
        d.total("기간 거래 합계", c.rows())
        d.product("장려금 (기준 초과분 × 율)", [basis, rate], terms, final=True)
    else:
        d.steps.append(Step(name="장려금 (기준 초과 시 합계 × 율)", operation="threshold_percentage",
                            inputs={"base_amount": total, "rate": rate, "threshold_amount": int(threshold)},
                            result=d.amount if total > int(threshold) else 0, txn_ids=list(c.finding.txn_ids),
                            term_ids=terms, final=True))
    return d


def unrecorded(c: Context) -> Draft:
    """미계상: 원장에 없는 이행의 증빙 금액. 원장에 없으므로 4번이 다시 계산할 단계는 없다."""
    d = Draft(formula="증빙의 미계상 이행 금액")
    shown = c.values.get("unrecorded_amount")
    if shown is None:
        d.missing = "미계상 이행 금액이 적힌 증빙"
        return d
    d.amount = int(d.add("미계상 금액", shown, c.finding.sources.get("unrecorded_amount", "2번 판정")))
    return d


# ── 정확성 ───────────────────────────────────────────────────────────
def amount_diff(c: Context) -> Draft:
    d = Draft()
    ledger = c.ledger(d)
    shown = c.values.get("evidence_amount")
    if shown is None:
        d.missing = "증빙 금액"
        return d
    d.add("증빙 금액", shown, c.finding.sources.get("evidence_amount", "2번 판정"))
    d.formula, d.amount = f"원장 {ledger:,} − 증빙 {int(shown):,}", ledger - int(shown)
    d.total("원장 금액", c.rows())
    return d


def unit_price_diff(c: Context) -> Draft:
    d = Draft()
    t = c.rows()[0]
    c.ledger(d)
    price = c.term_field(d, "contract_unit_price", "amount")
    qty = t.quantity or 0
    if price is None or not qty or t.unit_price is None:
        d.missing = "계약 단가와 수량"
        return d
    d.add("원장 단가", t.unit_price, f"원장 {t.txn_id}")
    d.add("수량", qty, f"원장 {t.txn_id}")
    d.formula, d.amount = f"({t.unit_price:,} − {int(price):,}) × {qty}", (t.unit_price - int(price)) * qty
    d.product("단가 차이 × 수량", [t.unit_price - int(price), qty], c.term_ids("contract_unit_price"), final=True)
    return d


# ── 성격·분류 ────────────────────────────────────────────────────────
def reclassify(c: Context) -> Draft:
    d = Draft()
    d.amount = c.ledger(d)
    d.total("재분류할 거래 금액 (상한)", c.rows(), final=True)
    frm = TREATMENT_LABELS.get(str(c.values.get("recorded_treatment")), "?")
    to = TREATMENT_LABELS.get(str(c.values.get("expected_treatment")), "?")
    d.formula = f"거래 금액을 {frm} → {to}"
    return d


def allocate(c: Context) -> Draft:
    """수행의무 분리: 금액 × 의무별 가격 ÷ 가격 합. 반올림 차이는 마지막 의무에."""
    d = Draft()
    amount = c.ledger(d)
    prices = {t: c.terms[t].amount for t in c.finding.price_term_ids if t in c.terms and c.terms[t].amount}
    if len(prices) < 2:
        d.missing = "수행의무별 개별 판매가격"
        return d
    total = sum(prices.values())  # type: ignore[arg-type]
    for t, p in prices.items():
        d.add(f"{c.terms[t].summary[:30]} 가격", p, t)
        d.product(f"배분 · {c.terms[t].summary[:30]}", [amount, ratio(p, total)], [t])  # type: ignore[arg-type]
        d.breakdown[t] = won(Decimal(amount) * p / total)  # type: ignore[operator]
    last = list(prices)[-1]
    d.breakdown[last] += amount - sum(d.breakdown.values())
    d.formula, d.amount = f"{amount:,} × 의무별 가격 ÷ {total:,}", amount
    return d


# ── 평가 ─────────────────────────────────────────────────────────────
def allowance(c: Context) -> Draft:
    """충당·감액: 매출채권은 채권 금액 − 회수 예상액, 그 밖은 증빙의 추정액. 없으면 계산 보류."""
    d = Draft()
    rows = c.rows()
    recovery = c.values.get("expected_recovery")
    if all(t.ledger == "AR" for t in rows) and recovery is not None:
        receivable = c.ledger(d)
        d.add("회수 예상액", recovery, c.finding.sources.get("expected_recovery", "2번 판정"))
        d.formula, d.amount = f"채권 {receivable:,} − 회수 예상 {int(recovery):,}", receivable - int(recovery)
        d.total("채권 금액", rows)
        return d
    estimate = c.values.get("estimated_amount")
    if estimate is None:
        d.missing = "충당·감액 금액의 추정 근거 (회수 예상액, 순실현가능가치, 예상 의무액)"
        return d
    d.formula = "증빙의 추정액"
    d.amount = int(d.add("추정액", estimate, c.finding.sources.get("estimated_amount", "2번 판정")))
    return d


FORMULAS = {"full": full, "prorate": prorate, "progress_excess": progress_excess, "limit_excess": limit_excess,
            "incentive": incentive, "amount_diff": amount_diff, "unit_price_diff": unit_price_diff,
            "reclassify": reclassify, "allocate": allocate, "allowance": allowance, "unrecorded": unrecorded}


def effect(calc: str, f: Finding, txns: dict[str, Transaction]) -> str:
    """회계 영향 (3번 의견 작성용 한 줄)."""
    sales = all(txns[i].ledger == "AR" for i in f.txn_ids)
    v = f.values
    return {
        "full": "매출 취소 → 다음 해 인식" if sales else "비용 취소 → 선급(다음 해 비용)",
        "prorate": "매출 → 선수수익(계약부채)" if sales else "비용 → 선급비용",
        "progress_excess": "초과 인식 매출 → 계약부채",
        "limit_excess": "한도 초과분 확인 (추가 계약·청구 오류 여부)",
        "incentive": "매출 차감 / 미지급 장려금(부채)",
        "amount_diff": "원장 금액을 증빙 금액으로 수정",
        "unit_price_diff": "원장 단가를 계약 단가로 수정",
        "reclassify": f"{TREATMENT_LABELS.get(str(v.get('recorded_treatment')), '?')} → "
                      f"{TREATMENT_LABELS.get(str(v.get('expected_treatment')), '?')}",
        "allocate": "수행의무별로 나눠 각각의 시점에 인식",
        "allowance": "대손충당금·충당부채·재고 감액",
        "unrecorded": "매출·매출채권 추가 계상" if sales else "비용·미지급금 추가 계상",
    }[calc]


def calculate(reviews: list[BundleReview], common_terms: list[ContractTerm], txns: list[Transaction],
              closing: date, proration: str = "auto") -> list[Adjustment]:
    by_id = {t.txn_id: t for t in txns}
    out: list[Adjustment] = []
    for r in reviews:
        terms = {t.term_id: t for t in [*r.terms, *common_terms]}
        for f in r.findings:
            if f.status != "issue" or f.calc is None:
                continue
            base = {"calc_id": f"C{len(out) + 1:03d}", "review_id": r.review_id, "assertion": f.assertion,
                    "calc": f.calc, "txn_ids": f.txn_ids, "effect": effect(f.calc, f, by_id),
                    "upper_bound": f.calc == "reclassify"}
            try:
                d = FORMULAS[f.calc](Context(f, by_id, terms, closing, proration))
            except Exception as exc:  # noqa: BLE001 — 한 판정의 계산이 실패해도 나머지는 계속
                d = Draft(missing=f"계산 실패 ({type(exc).__name__}) — 계산 입력 확인")
            out.append(Adjustment(**base, status="pending" if d.missing else "done", formula=d.formula,
                                  inputs=d.inputs, amount=None if d.missing else d.amount, breakdown=d.breakdown,
                                  steps=d.steps, missing_item=d.missing))
    return out
