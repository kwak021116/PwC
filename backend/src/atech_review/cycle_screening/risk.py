"""assess_risk 노드 (Code) — 순환 수준 진단과 중요성 계산."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..schema import NormalizedData
from .models import Materiality, RiskAssessment
from .procedures import is_expense


def _years(data: NormalizedData) -> tuple[str | None, str | None]:
    years = sorted({y for values in data.financials.items.values() for y in values})
    if not years:
        return None, None
    return (years[-2] if len(years) >= 2 else None), years[-1]


def _item(data: NormalizedData, names: list[str]) -> tuple[str, dict[str, float]] | None:
    items = data.financials.items
    for name in names:
        if name in items:
            return name, items[name]
    return None


def _growth(values: dict[str, float], prev: str | None, cur: str | None) -> float | None:
    if prev is None or cur is None or not values.get(prev) or cur not in values:
        return None
    return values[cur] / values[prev] - 1


def materiality(data: NormalizedData, cfg: dict[str, Any]) -> Materiality:
    """이익 기준(이익이 0 이하이거나 없으면 매출 기준)으로 전체 중요성·수행중요성·명백히 사소한 금액을 계산한다."""
    _, cur = _years(data)
    basis_cfg = cfg["basis_items"]
    found = _item(data, basis_cfg["operating_income"])
    if found and cur and found[1].get(cur, 0) > 0:
        basis, (name, values), ratio = "operating_income", found, cfg["operating_income_ratio"]
    else:
        found = _item(data, basis_cfg["revenue"])
        if found and cur and found[1].get(cur, 0) > 0:
            basis, (name, values), ratio = "revenue", found, cfg["revenue_ratio"]
        else:  # 재무요약에서 기준을 못 찾으면 원장 매출 합계를 쓴다
            total = float(sum(t.amount for t in data.sales))
            basis, name, ratio, cur = "revenue", "매출원장 합계", cfg["revenue_ratio"], "ledger"
            values = {"ledger": total}
    amount = float(values[cur])
    overall = int(amount * ratio)
    return Materiality(basis=basis, basis_item=name, basis_amount=amount, overall=overall,
                       performance=int(overall * cfg["performance_ratio"]),
                       trivial=int(overall * cfg["trivial_ratio"]))


def assess_risk(data: NormalizedData, closing: date, cfg: dict[str, Any]) -> RiskAssessment:
    risk_cfg = cfg["risk"]
    mat = materiality(data, cfg["materiality"])
    prev, cur = _years(data)
    indicators: dict[str, Any] = {"years": [prev, cur]}
    elevated: list[str] = []
    notes: list[str] = []

    revenue = _item(data, cfg["materiality"]["basis_items"]["revenue"])
    revenue_growth = _growth(revenue[1], prev, cur) if revenue else None
    indicators["revenue_growth"] = None if revenue_growth is None else round(revenue_growth, 4)

    # XC-1 매출채권 증가율 vs 매출 증가율, 회수기간
    receivable = _item(data, risk_cfg["receivable_items"])
    if receivable and revenue and revenue_growth is not None:
        ar_growth = _growth(receivable[1], prev, cur)
        indicators["receivable_growth"] = None if ar_growth is None else round(ar_growth, 4)
        dso = {y: round(receivable[1][y] / revenue[1][y] * 365, 1)
               for y in (prev, cur) if y and receivable[1].get(y) and revenue[1].get(y)}
        indicators["days_sales_outstanding"] = dso
        if ar_growth is not None and ar_growth - revenue_growth > risk_cfg["receivable_growth_tolerance"]:
            elevated.append("revenue_collection.occurrence")
            notes.append(f"XC-1 매출채권 증가율 {ar_growth:.1%}가 매출 증가율 {revenue_growth:.1%}보다 "
                         f"{ar_growth - revenue_growth:.1%}p 높음 (회수기간 {dso})")
    else:
        notes.append("XC-1 매출채권 또는 전기 매출 자료가 없어 회수 위험을 계산하지 못함")

    # XC-3 결산월 매출 비중의 전기 대비 변화
    monthly = data.financials.monthly_sales
    closing_label = next((label for label in monthly if re.match(rf"^0?{closing.month}월$", label)), None)
    if closing_label and prev and cur:
        shares = {}
        for year in (prev, cur):
            total = sum(v.get(year, 0) for v in monthly.values())
            if total:
                shares[year] = round(monthly[closing_label].get(year, 0) / total, 4)
        indicators["closing_month_share"] = shares
        if len(shares) == 2 and shares[cur] - shares[prev] > risk_cfg["closing_month_share_tolerance"]:
            elevated.append("revenue_collection.cutoff")
            notes.append(f"XC-3 결산월 매출 비중 {shares[cur]:.1%} (전기 {shares[prev]:.1%})")
    else:
        notes.append("XC-3 월별 매출 전기 자료가 없어 결산월 비중을 비교하지 못함")

    # 비용 계정 증가율 (재무요약에 있는 계정만)
    natures = cfg["account_natures"]
    growth_by_account = {}
    for account in sorted({t.account_name for t in data.expenses if t.account_name and is_expense(t, cfg)}):
        values = data.financials.items.get(account)
        growth = _growth(values, prev, cur) if values else None
        if growth is not None:
            growth_by_account[account] = round(growth, 4)
        if account not in natures:
            notes.append(f"계정 '{account}'의 성격이 설정(account_natures)에 없어 추세 기대치를 정하지 못함")
    indicators["account_growth"] = growth_by_account
    indicators["materiality"] = mat.model_dump()
    for item in cfg["risk"].get("presumed", []):
        if item.get("rebuttal"):
            notes.append(f"{item['key']}: 가정 반박 — {item['rebuttal']}")
        elif item["key"] not in elevated:
            elevated.append(item["key"])
            notes.append(f"{item['key']}: {item['basis']}")
    return RiskAssessment(materiality=mat, indicators=indicators, elevated=elevated, notes=notes)
