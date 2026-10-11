"""To-Be 1 (Code) — 거래 검색·집계·비교 계산.

원장 색인, 거래처 프로필, 판정 표의 행 작성, Tool(tools.py)이 쓰는 거래처 이력·거래 비교를 계산한다.
모든 필드를 같은 방식으로 요약하며 판정하지 않는다. 분석적 절차는 analytics.py에 있다.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import date

from .schema import (
    CounterpartyProfile,
    NormalizedData,
    ScreeningContext,
    Transaction,
)

NUMERIC_FIELDS = ("amount", "quantity", "unit_price")
TEXT_FIELDS = ("item_name", "account_name", "country", "memo")
FIELD_LABELS = {"amount": "금액", "quantity": "수량", "unit_price": "단가", "item_name": "품목",
                "account_name": "계정", "country": "국가", "memo": "비고/적요", "ship_lag_days": "거래일→출고일 일수"}


# ── 기본 집계 ─────────────────────────────────────────────────────────
def build_profiles(txns: list[Transaction]) -> dict[str, CounterpartyProfile]:
    groups: dict[str, list[Transaction]] = defaultdict(list)
    for t in txns:
        groups[t.counterparty_code].append(t)
    ledger_total = sum(t.amount for t in txns) or 1
    totals = {c: sum(t.amount for t in g) for c, g in groups.items()}
    counts = {c: len(g) for c, g in groups.items()}

    profiles: dict[str, CounterpartyProfile] = {}
    for code, items in groups.items():
        foreign = {t.is_foreign for t in items if t.is_foreign is not None}
        countries = Counter(t.country for t in items if t.country)
        profiles[code] = CounterpartyProfile(
            counterparty_code=code,
            counterparty_name=items[0].counterparty_name,
            ledger=items[0].ledger,
            txn_count=len(items),
            total_amount=totals[code],
            first_date=min(t.date for t in items),
            last_date=max(t.date for t in items),
            active_months=sorted({t.date.month for t in items}),
            is_foreign=(True in foreign) if foreign else None,
            country=countries.most_common(1)[0][0] if countries else None,
            amount_rank=1 + sum(v > totals[code] for v in totals.values()),
            count_rank=1 + sum(v > counts[code] for v in counts.values()),
            share_of_ledger=round(totals[code] / ledger_total, 4),
        )
    return profiles


def build_context(data: NormalizedData, closing: date) -> ScreeningContext:
    return ScreeningContext(
        closing_date=closing,
        profiles=list(build_profiles(data.sales).values()) + list(build_profiles(data.expenses).values()),
    )


def cv(values: list[float]) -> float | None:
    if len(values) < 2 or statistics.mean(values) == 0:
        return None
    return round(statistics.pstdev(values) / statistics.mean(values), 3)


def ship_lag(t: Transaction) -> int | None:
    return (t.ship_date - t.date).days if t.ship_date else None


def outside_range(value: float, others: list[float]) -> float:
    """다른 값들의 범위(최소~최대) 밖으로 벗어난 정도. 범위 안이면 0, 위로 +, 아래로 -."""
    lo, hi = min(others), max(others)
    if value > hi:
        return value / hi - 1
    if value < lo:
        return value / lo - 1
    return 0.0


def _won(v: float) -> str:
    return f"{int(v):,}원"


def _norm(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _num_summary(values: list[float]) -> str:
    return (f"최소 {min(values):,.0f} · 최대 {max(values):,.0f} · 평균 {statistics.mean(values):,.0f}"
            + (f" · 변동계수 {cv(values)}" if len(values) > 1 else ""))


# ── Tool이 쓰는 계산·서술 ─────────────────────────────────────────────
class LedgerIndex:
    """원장 색인. Tool 호출마다 원장을 다시 읽지 않도록 거래처별로 묶어 둔다."""

    def __init__(self, data: NormalizedData, ctx: ScreeningContext):
        self.closing = ctx.closing_date
        self.financials = data.financials
        self.ledgers = {"AR": data.sales, "AP": data.expenses}
        self.by_id = {t.txn_id: t for t in data.sales + data.expenses}
        self.by_party: dict[str, dict[str, list[Transaction]]] = {"AR": defaultdict(list), "AP": defaultdict(list)}
        for ledger, txns in self.ledgers.items():
            for t in sorted(txns, key=lambda t: (t.date, t.txn_id)):
                self.by_party[ledger][t.counterparty_code].append(t)
        self.profiles = {"AR": build_profiles(data.sales), "AP": build_profiles(data.expenses)}

    def resolve(self, ledger: str | None, ref: str) -> tuple[str, str] | None:
        """거래처 표기(코드, 이름, '이름(코드)')를 (원장, 코드)로 바꾼다. 원장을 모르면 두 원장 모두 찾는다."""
        aliases = {"AR": "AR", "매출": "AR", "매출원장": "AR", "SALES": "AR",
                   "AP": "AP", "비용": "AP", "비용원장": "AP", "EXPENSE": "AP"}
        lg = aliases.get((ledger or "").strip().upper()) or aliases.get((ledger or "").strip())
        ref = (ref or "").strip()
        inner = ref[ref.rfind("(") + 1:ref.rfind(")")].strip() if "(" in ref and ref.endswith(")") else None
        name = _norm(ref.split("(")[0]) if ref else ""
        for lgr in ([lg] if lg else ["AR", "AP"]):
            profiles = self.profiles[lgr]
            for key in (ref, inner):
                if key and key in profiles:
                    return lgr, key
            for code, p in profiles.items():
                if name and _norm(p.counterparty_name) == name:
                    return lgr, code
        return None

    def txn_line(self, t: Transaction) -> str:
        """전표 1건의 모든 필드를 같은 형식으로 쓴다."""
        parts = [t.txn_id, f"거래일 {t.date}(결산일까지 {(self.closing - t.date).days}일)",
                 f"{t.counterparty_name}({t.counterparty_code})"]
        if t.ship_date:
            parts.append(f"출고일 {t.ship_date}(거래일→출고일 {ship_lag(t)}일)")
        for f in ("country", "item_name", "account_name"):
            if getattr(t, f):
                parts.append(f"{FIELD_LABELS[f]} {getattr(t, f)}")
        if t.quantity is not None:
            parts.append(f"수량 {t.quantity:,}")
        if t.unit_price is not None:
            parts.append(f"단가 {t.unit_price:,}")
        parts.append(f"금액 {_won(t.amount)}")
        parts.append(f"비고/적요 {t.memo or '-'}")
        return " | ".join(parts)

    def field_summary(self, txns: list[Transaction]) -> list[str]:
        """주어진 거래들의 모든 필드를 같은 방식으로 요약한다 (숫자: 분포, 문자: 값별 건수)."""
        lines = []
        for f in NUMERIC_FIELDS:
            vals = [getattr(t, f) for t in txns if getattr(t, f) is not None]
            if vals:
                lines.append(f"{FIELD_LABELS[f]}: {_num_summary(vals)}")
        lags = [ship_lag(t) for t in txns if ship_lag(t) is not None]
        if lags:
            lines.append(f"{FIELD_LABELS['ship_lag_days']}: "
                         + ", ".join(f"{k}일 {v}건" for k, v in sorted(Counter(lags).items())))
        for f in TEXT_FIELDS:
            vals = Counter(getattr(t, f) or "-" for t in txns if t.ledger == "AR" or f != "country")
            if any(k != "-" for k in vals):
                lines.append(f"{FIELD_LABELS[f]}: " + ", ".join(f"'{k}' {v}건" for k, v in vals.most_common()))
        return lines

    def profile_line(self, p: CounterpartyProfile) -> str:
        where = f" · {'해외' if p.is_foreign else '국내'} {p.country}" if p.country else ""
        return (f"{p.counterparty_name}({p.counterparty_code}){where} · 연간 {p.txn_count}건 · "
                f"{_won(p.total_amount)}(원장의 {p.share_of_ledger:.1%}) · 거래한 달 {len(p.active_months)}개월 · "
                f"첫 거래 {p.first_date} · 마지막 {p.last_date}")

    def profile_detail(self, ledger: str, code: str) -> tuple[str, list[str]]:
        p = self.profiles[ledger][code]
        txns = self.by_party[ledger][code]
        lines = [self.profile_line(p),
                 f"금액 순위 {p.amount_rank}위 · 건수 순위 {p.count_rank}위 (거래처 {len(self.profiles[ledger])}곳 중)",
                 f"거래한 달: {p.active_months}"]
        lines += self.field_summary(txns)
        lines.append("거래 목록:")
        lines += [f"- {self.txn_line(t)}" for t in txns]
        return "\n".join(lines), [t.txn_id for t in txns]

    def compare(self, txn_id: str) -> tuple[str, list[str]]:
        """거래 1건과 같은 거래처의 다른 거래를 같은 필드끼리 나란히 보여준다."""
        t = self.by_id[txn_id]
        others = [o for o in self.by_party[t.ledger][t.counterparty_code] if o.txn_id != txn_id]
        lines = [f"대상: {self.txn_line(t)}"]
        if not others:
            lines.append("같은 거래처의 다른 거래: 없음 (비교 대상 없음)")
            return "\n".join(lines), [txn_id]
        lines.append(f"같은 거래처의 다른 거래 {len(others)}건")
        avg = statistics.mean(o.amount for o in others)
        lines.append(f"금액: 대상 {_won(t.amount)} · 다른 거래 평균 {_won(avg)} (대상/평균 {t.amount / avg:.2f})")
        lines += [f"다른 거래 {s}" for s in self.field_summary(others)]
        lines.append("다른 거래 목록:")
        lines += [f"- {self.txn_line(o)}" for o in others]
        return "\n".join(lines), [txn_id] + [o.txn_id for o in others]

    def variation(self, ledger: str, code: str) -> tuple[str, float] | None:
        """거래처의 거래 조건 변동 정도: 단가가 있으면 단가 변동계수, 없으면 금액 변동계수 (거래 2건 미만이면 None)."""
        txns = self.by_party[ledger][code]
        prices = [t.unit_price for t in txns if t.unit_price is not None]
        if len(prices) >= 2:
            return "단가 변동계수", cv(prices) or 0.0
        amounts = [t.amount for t in txns]
        return ("금액 변동계수", cv(amounts) or 0.0) if len(amounts) >= 2 else None

    def usual_line(self, t: Transaction) -> str:
        """거래 1건을 같은 거래처의 다른 거래(평소)와 같은 필드끼리 비교한 값. 판정하지 않고 수치만 쓴다."""
        others = [o for o in self.by_party[t.ledger][t.counterparty_code] if o.txn_id != t.txn_id]
        if not others:
            return "평소 대비: 같은 거래처의 다른 거래 없음 (비교 불가)"
        amounts = [o.amount for o in others]
        out = outside_range(t.amount, amounts)
        parts = [f"다른 거래 {len(others)}건 금액 범위 {min(amounts):,}~{max(amounts):,} · 대상/평균 "
                 f"{t.amount / statistics.mean(amounts):.2f} · 범위 밖 정도 {'범위 안' if out == 0 else f'{out:+.1%}'}"]
        if t.unit_price is not None:
            same = [o.unit_price for o in others if o.item_name == t.item_name and o.unit_price is not None]
            avg_price = statistics.mean(same) if same else None
            parts.append(f"같은 품목 단가 평균 {avg_price:,.0f}(대상/평균 {t.unit_price / avg_price:.2f})"
                         if avg_price else "같은 품목 다른 거래 없음")
        if ship_lag(t) is not None:
            lags = Counter(ship_lag(o) for o in others if ship_lag(o) is not None)
            parts.append("다른 거래 출고 간격 " + (", ".join(f"{k}일 {v}건" for k, v in sorted(lags.items())) or "-"))
        for f in ("memo", "account_name"):
            if getattr(t, f) is not None:
                n = sum(getattr(o, f) == getattr(t, f) for o in others)
                parts.append(f"같은 {FIELD_LABELS[f]} 다른 거래 {n}건")
        return "평소 대비: " + " · ".join(parts)

    def row_text(self, row_id: str, ledger: str, code: str, in_scope: list[Transaction], max_lines: int) -> str:
        """표의 한 행: 거래처 연간 개요, 분석 절차에 걸린 거래와 평소 대비, 연간 필드 요약 (모든 거래처에 같은 형식)."""
        p = self.profiles[ledger][code]
        lines = [f"[{row_id}] {self.profile_line(p)} · 금액 순위 {p.amount_rank}위 · 건수 순위 {p.count_rank}위",
                 f"  분석 절차에 걸린 거래 {len(in_scope)}건 · {_won(sum(t.amount for t in in_scope))}:"]
        for t in in_scope[:max_lines]:
            lines += [f"    - {self.txn_line(t)}", f"      {self.usual_line(t)}"]
        if len(in_scope) > max_lines:
            lines.append(f"    - … 외 {len(in_scope) - max_lines}건")
        lines += [f"  연간 {x}" for x in self.field_summary(self.by_party[ledger][code])]
        return "\n".join(lines)
