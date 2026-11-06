"""procedures 노드 (Code) — 순환별 분석 절차. 각 절차는 사유 코드 하나를 거래처 단위 Signal로 만든다.

절차는 특정 거래처·금액을 쓰지 않고, 모든 기준값은 config/cycle_screening.yaml의 reasons에 있다.
필요한 열이 원장에 없으면 그 절차는 "수행 불가"로 진단에 남긴다 (조용히 통과시키지 않는다).
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from ..facts import LedgerIndex, cv, outside_range, ship_lag
from ..schema import NormalizedData, Transaction
from .models import RiskAssessment, Signal


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month + 1


def _won(v: float) -> str:
    return f"{int(v):,}원"


def _norm_name(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


class _Collector:
    def __init__(self, reasons: dict[str, Any], ledger: str):
        self.reasons = reasons
        self.ledger = ledger
        self.signals: list[Signal] = []
        self.diagnostics: list[dict[str, Any]] = []

    def add(self, code: str, counterparty_code: str, txns: list[Transaction], fact: str) -> None:
        if not txns:
            return
        r = self.reasons[code]
        self.signals.append(Signal(
            code=code, cycle=r["cycle"], assertion=r["assertion"], effect=r["effect"],
            priority=r.get("priority", "Low"), ledger=self.ledger, counterparty_code=counterparty_code,
            txn_ids=[t.txn_id for t in txns], fact=fact))

    def unavailable(self, code: str, missing: str) -> None:
        self.diagnostics.append({"type": "procedure_unavailable", "code": code,
                                 "name": self.reasons[code]["name"], "missing": missing})

    def diagnose(self, code: str, **values: Any) -> None:
        self.diagnostics.append({"type": "diagnostic", "code": code, "name": self.reasons[code]["name"], **values})


def _has(txns: list[Transaction], field: str) -> bool:
    return any(getattr(t, field) is not None for t in txns)


# ── 매출·수금 ─────────────────────────────────────────────────────────
def revenue_signals(data: NormalizedData, index: LedgerIndex, risk: RiskAssessment,
                    cfg: dict[str, Any]) -> tuple[list[Signal], list[dict[str, Any]]]:
    R = cfg["reasons"]
    out = _Collector(R, "AR")
    closing = index.closing
    sales = data.sales
    by_party = index.by_party["AR"]
    profiles = index.profiles["AR"]
    if not sales:
        return [], [{"type": "procedure_unavailable", "code": "AR", "name": "매출원장", "missing": "거래 없음"}]
    has_ship, has_price = _has(sales, "ship_date"), _has(sales, "unit_price")
    if not has_ship:
        out.unavailable("RC-2", "출고일")
        out.unavailable("RC-3", "출고일")
    if not has_price:
        for code in ("RT-3", "RA-1", "RA-2", "RA-4"):
            out.unavailable(code, "단가")

    window = R["RC-1"]["window_days"]
    start = closing - timedelta(days=window - 1)
    q_start = closing - timedelta(days=R["RO-1"]["window_days"] - 1)
    home = {c.lower() for c in cfg["home_country"]}

    # 같은 품목의 다른 고객 단가 (RA-2)
    price_by_item: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for t in sales:
        if t.item_name and t.unit_price is not None:
            price_by_item[t.item_name][t.counterparty_code].append(t.unit_price)
    memo_count = Counter(t.memo for t in sales if t.memo)
    item_count = Counter(t.item_name for t in sales if t.item_name)

    # RT-1 매출 집중 상위
    ranked = sorted(profiles.values(), key=lambda p: -p.total_amount)
    top = {p.counterparty_code for p in ranked[:max(1, math.ceil(len(ranked) * R["RT-1"]["top_ratio"]))]}
    # RT-3 단가 변동계수 (거래처별)
    variation = {code: index.variation("AR", code) for code in by_party}
    priced = {code: v[1] for code, v in variation.items() if v and v[0] == "단가 변동계수"}
    expense_names = {_norm_name(t.counterparty_name) for t in data.expenses}

    for code, txns in by_party.items():
        p = profiles[code]
        # RC-1 결산 직전 기록
        hit = [t for t in txns if start <= t.date <= closing]
        out.add("RC-1", code, hit, f"결산 전 {window}일({start}~{closing}) 기록 "
                + ", ".join(f"{t.txn_id} {t.date} {_won(t.amount)}" for t in hit))
        if has_ship:
            # RC-2 결산일 이전 인식 · 결산일 이후 출고 (기간 경계를 넘는 인식)
            hit = [t for t in txns if t.ship_date and t.date <= closing < t.ship_date]
            out.add("RC-2", code, hit, ", ".join(f"{t.txn_id} 인식 {t.date} · 출고 {t.ship_date} (결산일 이후 출고)"
                                                 for t in hit))
            # RC-3 결산 직전 거래의 출고·인식 간격이 평소와 다름
            hit = []
            for t in (t for t in txns if start <= t.date <= closing):
                lags = {ship_lag(o) for o in txns if o.txn_id != t.txn_id and ship_lag(o) is not None}
                if ship_lag(t) is not None and len(lags) >= R["RC-3"]["min_peers"] and ship_lag(t) not in lags:
                    hit.append(t)
            out.add("RC-3", code, hit, ", ".join(f"{t.txn_id} 출고 간격 {ship_lag(t)}일" for t in hit)
                    + " (같은 거래처 다른 거래와 다름)")
        # RO-1 결산 분기 신규, RO-2 비교 이력 없음, RO-3 해외 신규
        new = p.first_date >= q_start
        no_history = len(p.active_months) < R["RO-2"]["min_history_months"]
        if new:
            out.add("RO-1", code, txns, f"첫 거래 {p.first_date} (결산 분기 시작 {q_start} 이후)")
        if no_history:
            out.add("RO-2", code, txns,
                    f"거래한 달 {len(p.active_months)}개월 · 연간 {p.txn_count}건 (비교할 이력 없음)")
        if p.is_foreign and (new or no_history):
            out.add("RO-3", code, txns, f"해외 거래처({p.country}) 신규·이력 없음")
        # RT-1 매출 집중, RT-2 정기 거래, RT-3 고정 단가
        if code in top:
            out.add("RT-1", code, txns, f"연간 매출 {_won(p.total_amount)} (원장의 {p.share_of_ledger:.1%}, "
                                        f"{p.amount_rank}위 · 상위 {R['RT-1']['top_ratio']:.0%})")
        span = _months_between(p.first_date, p.last_date)
        coverage = len(p.active_months) / span
        if len(p.active_months) >= R["RT-2"]["min_months"] and coverage >= R["RT-2"]["min_coverage"]:
            out.add("RT-2", code, txns, f"{p.first_date}~{p.last_date} {span}개월 중 {len(p.active_months)}개월 거래 "
                                        f"(월 커버리지 {coverage:.0%}) — 연간 계약 가능성")
        n_priced = sum(t.unit_price is not None for t in txns)
        if code in priced and n_priced >= R["RT-3"]["min_txns"] and priced[code] <= R["RT-3"]["max_cv"]:
            out.add("RT-3", code, txns, f"단가 {n_priced}건의 변동계수 {priced[code]} "
                                        f"(±{R['RT-3']['max_cv']:.0%} 이내) — 고정 계약단가 징후")
        # RA-1·RA-2·RA-3 정확성 (LLM 판정), RA-4 산술 불일치
        ra1, ra2, ra3, ra4 = [], [], [], []
        for t in txns:
            others = [o for o in txns if o.txn_id != t.txn_id]
            if t.unit_price is not None and t.item_name:
                same = [o.unit_price for o in others if o.item_name == t.item_name and o.unit_price is not None]
                if same and abs(t.unit_price / statistics.mean(same) - 1) > R["RA-1"]["tolerance"]:
                    ra1.append((t, t.unit_price / statistics.mean(same)))
                other_customers = [statistics.mean(v) for c, v in price_by_item[t.item_name].items() if c != code]
                if len(other_customers) >= R["RA-2"]["min_peers"]:
                    med = statistics.median(other_customers)
                    if med and abs(t.unit_price / med - 1) > R["RA-2"]["tolerance"]:
                        ra2.append((t, t.unit_price / med))
            if others:
                off = outside_range(t.amount, [o.amount for o in others])
                if abs(off) > R["RA-3"]["tolerance"]:
                    ra3.append((t, off))
            if t.quantity is not None and t.unit_price is not None:
                if abs(t.quantity * t.unit_price - t.amount) > R["RA-4"]["tolerance_won"]:
                    ra4.append(t)
        out.add("RA-1", code, [t for t, _ in ra1], ", ".join(f"{t.txn_id} 단가가 같은 품목 평균의 {r:.2f}배"
                                                              for t, r in ra1))
        out.add("RA-2", code, [t for t, _ in ra2], ", ".join(f"{t.txn_id} 단가가 같은 품목 다른 고객 중앙값의 {r:.2f}배"
                                                              for t, r in ra2))
        out.add("RA-3", code, [t for t, _ in ra3], ", ".join(f"{t.txn_id} 금액이 다른 거래 범위에서 {r:+.1%}"
                                                              for t, r in ra3))
        out.add("RA-4", code, ra4, ", ".join(f"{t.txn_id} 수량 {t.quantity:,} × 단가 {t.unit_price:,} ≠ "
                                             f"공급가액 {t.amount:,}" for t in ra4))
        # RX-1 필드 모순, RX-2 적요 없음, RX-3 희소 문구
        rx1 = [t for t in txns if t.country and t.is_foreign is not None
               and (t.country.lower() in home) == bool(t.is_foreign)]
        out.add("RX-1", code, rx1, ", ".join(f"{t.txn_id} 국가 {t.country} · 국내외 구분 "
                                             f"{'해외' if t.is_foreign else '국내'}" for t in rx1))
        out.add("RX-2", code, [t for t in txns if not t.memo], "적요 없음")
        rare = [t for t in txns
                if (t.memo and memo_count[t.memo] == 1) or (t.item_name and item_count[t.item_name] == 1)]
        out.add("RX-3", code, rare, ", ".join(f"{t.txn_id} '{t.memo or t.item_name}'" for t in rare)
                + " (원장에 한 번만 나옴)")
        # XC-4 매출·매입 양쪽 거래처
        if _norm_name(p.counterparty_name) in expense_names:
            out.add("XC-4", code, txns, "같은 거래처가 비용원장에도 있음 (상계·순환거래 가능성)")
    return out.signals, out.diagnostics


# ── 구매·지급 ─────────────────────────────────────────────────────────
def expense_signals(data: NormalizedData, index: LedgerIndex, risk: RiskAssessment,
                    cfg: dict[str, Any]) -> tuple[list[Signal], list[dict[str, Any]]]:
    R = cfg["reasons"]
    out = _Collector(R, "AP")
    closing = index.closing
    expenses = data.expenses
    by_party = index.by_party["AP"]
    profiles = index.profiles["AP"]
    if not expenses:
        return [], [{"type": "procedure_unavailable", "code": "AP", "name": "비용원장", "missing": "거래 없음"}]
    has_account = _has(expenses, "account_name")
    if not has_account:
        for code in ("PO-2", "PO-3", "PC-1", "PP-1", "PT-1", "PT-2"):
            out.unavailable(code, "계정과목")
    natures = cfg["account_natures"]
    mat = risk.materiality
    q_start = closing - timedelta(days=R["PO-4"]["window_days"] - 1)
    memo_count = Counter(t.memo for t in expenses if t.memo)

    for code, txns in by_party.items():
        p = profiles[code]
        # PO-1 중복 의심
        dup: set[str] = set()
        for i, a in enumerate(txns):
            for b in txns[i + 1:]:
                if a.amount == b.amount and abs((b.date - a.date).days) <= R["PO-1"]["window_days"]:
                    dup |= {a.txn_id, b.txn_id}
        hit = [t for t in txns if t.txn_id in dup]
        out.add("PO-1", code, hit, "같은 금액이 가까운 날짜에 반복: "
                + ", ".join(f"{t.txn_id} {t.date} {_won(t.amount)}" for t in hit))
        # PO-4 결산 분기 신규 거래처
        if p.first_date >= q_start:
            out.add("PO-4", code, txns, f"첫 거래 {p.first_date} (결산 분기 시작 {q_start} 이후)")
        # PX-1 적요 없음·희소 문구
        rare = [t for t in txns if not t.memo or memo_count[t.memo] == 1]
        out.add("PX-1", code, rare, ", ".join(f"{t.txn_id} 적요 '{t.memo or '-'}'" for t in rare))

        if not has_account:
            continue
        groups: dict[str | None, list[Transaction]] = defaultdict(list)
        for t in txns:
            groups[t.account_name].append(t)
        for account, items in groups.items():
            items.sort(key=lambda t: t.date)
            months = Counter(t.date.month for t in items)
            span = _months_between(items[0].date, items[-1].date)
            amounts_cv = cv([t.amount for t in items])
            # PO-3 연중 균등한 정기 고정비 (LLM 판정) / PO-2 짧은 기간 유사 금액 군집 (포함)
            regular = (len(months) >= R["PO-3"]["min_months"] and len(months) / span >= R["PO-3"]["min_coverage"]
                       and max(months.values()) == 1 and (amounts_cv or 0) <= R["PO-3"]["max_cv"])
            if regular:
                out.add("PO-3", code, items, f"{account} {span}개월 중 {len(months)}개월, 달마다 1건 · "
                                             f"금액 변동계수 {amounts_cv} — 정기 고정비 패턴")
            else:
                cluster: set[str] = set()
                for i, first in enumerate(items):
                    w = [t for t in items[i:] if (t.date - first.date).days <= R["PO-2"]["window_days"]]
                    if len(w) >= R["PO-2"]["min_count"] and (cv([t.amount for t in w]) or 0) <= R["PO-2"]["max_cv"]:
                        cluster |= {t.txn_id for t in w}
                hit = [t for t in items if t.txn_id in cluster]
                if hit:
                    out.add("PO-2", code, hit,
                            f"{account}에서 {R['PO-2']['window_days']}일 안에 {len(hit)}건이 유사 금액"
                            f"(변동계수 {cv([t.amount for t in hit])}): "
                            + ", ".join(f"{t.date} {_won(t.amount)}" for t in hit))
            # PC-1 자본적 지출 가능 계정의 고액 비용 (건별 금액이 수행중요성 이상)
            nature = natures.get(account or "")
            if nature and nature.get("capex_risk"):
                big = [t for t in items if t.amount >= mat.performance]
                out.add("PC-1", code, big, f"{account} 건별 {', '.join(_won(t.amount) for t in big)} "
                                           f"(수행중요성 {_won(mat.performance)} 이상)")

    if has_account:
        # PP-1 결산월 비용 집중 (계정별)
        by_account: dict[str | None, list[Transaction]] = defaultdict(list)
        for t in expenses:
            by_account[t.account_name].append(t)
        limit = R["PP-1"]["month_share_multiple"] / 12
        for account, items in by_account.items():
            total = sum(t.amount for t in items) or 1
            closing_month = [t for t in items if t.date.year == closing.year and t.date.month == closing.month]
            share = sum(t.amount for t in closing_month) / total
            if share > limit:
                parties: dict[str, list[Transaction]] = defaultdict(list)
                for t in closing_month:
                    parties[t.counterparty_code].append(t)
                for code, hit in parties.items():
                    out.add("PP-1", code, hit, f"{account}의 결산월 비중 {share:.1%} (평균 대비 {share * 12:.1f}배)")
        # PT-1·PT-2 계정 증가율 vs 성격별 기대치 (재무요약 기준, 진단)
        revenue_growth = risk.indicators.get("revenue_growth")
        for account, growth in risk.indicators.get("account_growth", {}).items():
            nature = natures.get(account)
            if nature is None or revenue_growth is None:
                continue
            expected = revenue_growth if nature["behavior"] == "variable" else cfg["fixed_cost_expected_growth"]
            diff = growth - expected
            if diff > R["PT-1"]["tolerance"]:
                out.diagnose("PT-1", account=account, growth=growth, expected=round(expected, 4), excess=round(diff, 4))
            elif diff < -R["PT-2"]["tolerance"]:
                out.diagnose("PT-2", account=account, growth=growth, expected=round(expected, 4),
                             shortfall=round(diff, 4))
    return out.signals, out.diagnostics
