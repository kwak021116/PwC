"""Agent가 인용한 사실(Claim)을 Code가 원장에서 다시 계산해 검산한다.

검산만 한다: 값이 원장과 맞는지 확인할 뿐, 어떤 사실이 중요한지·선정할지 제외할지는 판단하지 않는다.
문장(analysis, reason)은 읽지 않는다.
"""

from __future__ import annotations

import re
import statistics
from datetime import date
from typing import Any

from .facts import LedgerIndex, cv, outside_range, ship_lag
from .schema import CLAIM_TYPES, Claim, Transaction

TXN_FIELDS = set(Transaction.model_fields) - {"source", "ledger"}
REL_TOL = 0.05  # 비율·변동계수 같은 계산값의 허용 오차 (상대)
ABS_TOL = 0.02  # 0 근처 값의 허용 오차 (절대)


def _num(value: Any) -> float | None:
    """'840,000,000원', '1.23배', '7.3%', '8.4억' 같은 표기를 숫자로 읽는다."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", text)
    if not m:
        return None
    n = float(m.group())
    if "억" in text:
        n *= 1e8
    elif "만" in text:
        n *= 1e4
    if "%" in text:
        n /= 100
    return n


def _close(claimed: float, actual: float) -> bool:
    return abs(claimed - actual) <= max(ABS_TOL, REL_TOL * abs(actual))


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def verify_claim(c: Claim, index: LedgerIndex, ledger: str, code: str) -> str | None:
    """검산 실패 사유를 돌려준다. 맞으면 None. 대상은 검토 중인 거래처로 한정한다."""
    if c.type not in CLAIM_TYPES:
        return f"알 수 없는 사실 유형 '{c.type}' (가능: {list(CLAIM_TYPES)})"
    party = index.by_party[ledger].get(code, [])
    own = {t.txn_id: t for t in party}
    profile = index.profiles[ledger].get(code)

    # 전표 대상 유형
    if c.type in ("days_to_closing", "ship_lag_days", "amount", "amount_ratio_to_others", "field_value",
                  "same_field_count"):
        t = own.get(c.txn_id or "")
        if t is None:
            return f"{c.type}: 전표 '{c.txn_id}'는 검토 중인 거래처 {code}의 전표가 아닙니다"
        if c.type == "days_to_closing":
            actual: Any = (index.closing - t.date).days
        elif c.type == "ship_lag_days":
            actual = ship_lag(t)
            if actual is None:
                return f"ship_lag_days: {t.txn_id}에는 출고일이 없습니다"
        elif c.type == "amount":
            actual = t.amount
        elif c.type == "amount_ratio_to_others":
            others = [o.amount for o in party if o.txn_id != t.txn_id]
            if not others:
                return f"amount_ratio_to_others: {code}에는 {t.txn_id} 외 다른 거래가 없어 비율을 계산할 수 없습니다"
            actual = round(t.amount / statistics.mean(others), 3)
        elif c.type == "same_field_count":
            field = (c.field or "").strip()
            if field not in TXN_FIELDS:
                return f"same_field_count: '{field}'는 전표 필드가 아닙니다 (가능: {sorted(TXN_FIELDS)})"
            actual = sum(getattr(o, field) == getattr(t, field) for o in party if o.txn_id != t.txn_id)
        else:
            field = (c.field or "").strip()
            if field == "ship_lag_days":
                actual = ship_lag(t)
            elif field in TXN_FIELDS:
                actual = getattr(t, field)
            else:
                return f"field_value: '{field}'는 전표 필드가 아닙니다 (가능: {sorted(TXN_FIELDS)})"
            if isinstance(actual, str):
                claimed = str(c.value).strip().strip("'\"")
                return None if claimed and claimed in actual else \
                    f"field_value: {t.txn_id}의 {field} 원문에 '{claimed}'가 없습니다 (실제: '{actual}')"
            if isinstance(actual, date):
                return None if _date(c.value) == actual else \
                    f"field_value: {t.txn_id}의 {field}는 {actual}입니다 (주장: {c.value})"
            if actual is None:
                return None if c.value in (None, "", "없음", "-") else \
                    f"field_value: {t.txn_id}의 {field} 값이 비어 있습니다 (주장: {c.value})"

    # 거래처 대상 유형
    elif c.type in ("txn_count", "active_months", "first_date", "share_of_ledger", "unit_price_cv"):
        if c.counterparty_code not in (None, code):
            return f"{c.type}: 거래처 '{c.counterparty_code}'는 검토 중인 거래처 {code}가 아닙니다"
        if profile is None:
            return f"{c.type}: 거래처 {code}가 원장에 없습니다"
        if c.type == "txn_count":
            actual = profile.txn_count
        elif c.type == "active_months":
            actual = len(profile.active_months)
        elif c.type == "first_date":
            return None if _date(c.value) == profile.first_date else \
                f"first_date: {code}의 첫 거래일은 {profile.first_date}입니다 (주장: {c.value})"
        elif c.type == "share_of_ledger":
            actual = profile.share_of_ledger
        else:
            txns = [t for t in party if not c.item or c.item in (t.item_name, t.item_code)]
            prices = [t.unit_price for t in txns if t.unit_price is not None]
            if len(prices) < 2:
                return "unit_price_cv: 단가가 있는 거래가 2건 미만이라 계산할 수 없습니다"
            actual = cv(prices)

    # 전표 목록 대상
    else:  # amount_cv
        bad = [x for x in c.txn_ids if x not in own]
        if len(c.txn_ids) < 2 or bad:
            return f"amount_cv: 검토 중인 거래처의 전표 2건 이상이 필요합니다 (잘못된 전표: {bad})"
        actual = cv([own[x].amount for x in c.txn_ids])

    claimed_n = _num(c.value)
    if claimed_n is None:
        return f"{c.type}: 값 '{c.value}'를 숫자로 읽을 수 없습니다"
    if c.type == "share_of_ledger" and (claimed_n > 1 or _close(claimed_n, float(actual) * 100)):
        claimed_n /= 100  # 퍼센트 숫자로 적은 경우 (7.3 → 0.073, 0.6 → 0.006)
    exact = c.type in ("days_to_closing", "ship_lag_days", "txn_count", "active_months", "same_field_count")
    ok = (round(claimed_n) == actual) if exact else _close(claimed_n, float(actual))
    return None if ok else f"{c.type}: 원장에서 계산한 값은 {actual}입니다 (주장: {c.value})"



def fact_check(check: dict[str, Any], txn_ids: list[str], index: LedgerIndex, ledger: str, code: str,
               peers: list[tuple[str, str]] | None = None) -> str | None:
    """원장 사실만으로 정해지는 점검 항목(by: code)을 계산한다. 해당하면 근거 사실 문장, 아니면 None.
    전표 대상 항목은 분석 절차에 걸린 전표(txn_ids) 중 하나라도 해당하면 해당한다.
    peers는 같은 표(관점)의 다른 거래처 (원장, 코드) 목록이다."""
    party = index.by_party[ledger].get(code, [])
    targets = [t for t in party if t.txn_id in set(txn_ids)]
    kind, tol = check["fact"], check.get("tolerance", 0)
    if kind == "peer_variation":
        own = index.variation(ledger, code)
        others = [v for v in (index.variation(lg, c) for lg, c in peers or []) if v and own and v[0] == own[0]]
        if own is None or len(others) < check.get("min_peers", 3):
            return None
        median = statistics.median(v[1] for v in others)
        if median > 0 and not (1 / tol <= own[1] / median <= tol):
            return f"{own[0]} {own[1]} (같은 표의 다른 거래처 중앙값 {median:.3f}의 {own[1] / median:.2f}배)"
        return None
    if kind == "history":
        months = len(index.profiles[ledger][code].active_months)
        return f"거래한 달 {months}개월" if months <= 1 else None
    for t in targets:
        others = [o for o in party if o.txn_id != t.txn_id]
        if kind == "ship" and t.ship_date:
            if t.ship_date > index.closing:
                return f"{t.txn_id} 출고일 {t.ship_date}이 결산일 이후"
            lags = {ship_lag(o) for o in others if ship_lag(o) is not None}
            if lags and ship_lag(t) not in lags:
                return f"{t.txn_id} 출고 간격 {ship_lag(t)}일 (다른 거래: {sorted(lags)}일)"
        elif kind == "amount" and others:
            out = outside_range(t.amount, [o.amount for o in others])
            if abs(out) > tol:
                return f"{t.txn_id} 금액이 다른 거래 범위에서 {out:+.1%}"
        elif kind == "price" and t.unit_price is not None:
            same = [o.unit_price for o in others if o.item_name == t.item_name and o.unit_price is not None]
            if same and abs(t.unit_price / statistics.mean(same) - 1) > tol:
                return f"{t.txn_id} 단가가 같은 품목 평균의 {t.unit_price / statistics.mean(same):.2f}배"
    return None
