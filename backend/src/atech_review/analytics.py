"""To-Be 2-1 (Code) — 분석적 절차로 Screening 모집단을 만든다.

감사 실무의 교과서적 분석 절차를 모든 원장에 같은 방식으로 적용한다. 특정 거래처·금액을 쓰지 않으며
모든 기준값은 settings.yaml(screening.procedures)에 근거와 함께 둔다.

  T1 추세 분석          비용 계정 증가율을 매출 증가율과 비교 → 기대보다 늘어난 계정의 집중 월을 드릴다운
  T2 기간 집중도(Cut-off) 결산일 직전 기간의 매출 거래 → 기간귀속 검토 대상
  T3 거래처 집중도       파레토(상위 20%) 매출 거래처 → 계약조건 반영 검토 대상
  T4 반복 패턴           (비용) 같은 거래처·계정의 짧은 기간 유사 금액 반복 / (매출) 매월 반복되는 정기 거래
  T5 완전성 검증 대상    결산 분기에 처음 나타났거나 연간 1건뿐인 신규 거래처 → 증빙 완전성 확인 대상
  참고: 벤포드 첫 자리 분포 (원장 단위 진단, 후보 선정에는 쓰지 않음)

각 결과는 교수님 문서의 4개 Screening 관점 중 하나로 묶인다. 후보 여부의 최종 판단은 AI(2-2)가 한다.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from .facts import LedgerIndex, cv
from .schema import Finding, NormalizedData, Population, PopulationItem, Transaction

YE_SALE, REPEAT_EXP, MAJOR_CUST, NEW_FOREIGN = "연말 고액매출", "반복적인 유사비용", "주요 고객 거래", "신규 해외거래"


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month + 1


# ── T1 추세 분석 ──────────────────────────────────────────────────────
def trend_analysis(data: NormalizedData, index: LedgerIndex, cfg: dict[str, Any]) -> tuple[list[tuple], dict]:
    """비용 계정의 전년 대비 증가율을 매출 증가율(기대치)과 비교하고, 초과한 계정의 집중 월을 드릴다운한다."""
    fin = data.financials.items
    years = sorted({y for v in fin.values() for y in v})
    out: list[tuple] = []
    diag: dict[str, Any] = {}
    if len(years) < 2 or "매출액" not in fin:
        return out, {"note": "전년 비교 자료 없음"}
    prev, cur = years[-2], years[-1]
    rev_growth = fin["매출액"][cur] / fin["매출액"][prev] - 1
    diag["매출액 증가율"] = round(rev_growth, 4)
    accounts = {t.account_name for t in data.expenses if t.account_name}
    for acc in sorted(accounts):
        if acc not in fin or prev not in fin[acc] or cur not in fin[acc]:
            continue
        growth = fin[acc][cur] / fin[acc][prev] - 1
        excess = growth - rev_growth
        diag[f"{acc} 증가율"] = round(growth, 4)
        if excess <= cfg["expense_growth_tolerance"]:
            continue
        txns = [t for t in data.expenses if t.account_name == acc]
        total = sum(t.amount for t in txns) or 1
        by_month: dict[int, list[Transaction]] = defaultdict(list)
        for t in txns:
            by_month[t.date.month].append(t)
        threshold = cfg["month_share_multiple"] / 12
        for month, items in sorted(by_month.items()):
            share = sum(t.amount for t in items) / total
            if share <= threshold:
                continue
            for t in items:
                out.append((REPEAT_EXP, t, Finding(
                    technique="T1 추세 분석",
                    description=(f"{acc} 증가율 {growth:.1%}가 매출 증가율 {rev_growth:.1%}보다 "
                                 f"{excess:.1%}p 높고, {month}월에 연간 {acc}의 {share:.1%}가 집중"),
                    metrics={"account": acc, "account_growth": round(growth, 4), "revenue_growth": round(rev_growth, 4),
                             "month": month, "month_share": round(share, 4)})))
    return out, diag


# ── T2 기간 집중도 (Cut-off) ───────────────────────────────────────────
def cutoff_analysis(data: NormalizedData, index: LedgerIndex, cfg: dict[str, Any]) -> tuple[list[tuple], dict]:
    days = cfg["cutoff_days"]
    start = index.closing - timedelta(days=days - 1)
    window = [t for t in data.sales if start <= t.date <= index.closing]
    total = sum(t.amount for t in data.sales) or 1
    share = sum(t.amount for t in window) / total
    expected = days / 365
    out = [(YE_SALE, t, Finding(
        technique="T2 기간 집중도",
        description=(f"결산일 직전 {days}일({start}~{index.closing}) 매출. 이 기간 매출이 연간의 {share:.1%} "
                     f"(일수 비례 기대치 {expected:.1%})"),
        metrics={"days_to_closing": (index.closing - t.date).days, "window_share": round(share, 4),
                 "expected_share": round(expected, 4)})) for t in window]
    return out, {"결산 직전 매출 비중": round(share, 4), "일수 비례 기대치": round(expected, 4), "거래 수": len(window)}


# ── T3 거래처 집중도 (파레토) ─────────────────────────────────────────
def concentration_analysis(data: NormalizedData, index: LedgerIndex, cfg: dict[str, Any]) -> tuple[list[tuple], dict]:
    profiles = sorted(index.profiles["AR"].values(), key=lambda p: -p.total_amount)
    n_top = max(1, math.ceil(len(profiles) * cfg["pareto_top_ratio"]))
    top = profiles[:n_top]
    covered = sum(p.total_amount for p in top) / (sum(p.total_amount for p in profiles) or 1)
    out = []
    for p in top:
        txns = index.by_party["AR"][p.counterparty_code]
        f = Finding(technique="T3 거래처 집중도",
                    description=(f"매출 상위 {cfg['pareto_top_ratio']:.0%}({n_top}곳) 거래처. "
                                 f"연간 매출 {p.share_of_ledger:.1%}, {p.amount_rank}위"),
                    metrics={"amount_rank": p.amount_rank, "share_of_ledger": p.share_of_ledger})
        out += [(MAJOR_CUST, t, f) for t in txns]
    return out, {"상위 거래처 수": n_top, "상위 거래처 매출 비중": round(covered, 4)}


# ── T4 반복 패턴 ──────────────────────────────────────────────────────
def repeat_analysis(data: NormalizedData, index: LedgerIndex, cfg: dict[str, Any]) -> tuple[list[tuple], dict]:
    out: list[tuple] = []
    # (비용) 같은 거래처·계정에서 짧은 기간 안에 유사 금액 반복 (분할·중복 청구 신호)
    groups: dict[tuple[str, str | None], list[Transaction]] = defaultdict(list)
    for t in data.expenses:
        groups[(t.counterparty_code, t.account_name)].append(t)
    n_exp = 0
    for items in groups.values():
        items.sort(key=lambda t: t.date)
        hit: set[str] = set()
        for i, start in enumerate(items):
            w = [t for t in items[i:] if (t.date - start.date).days <= cfg["repeat_window_days"]]
            if len(w) >= cfg["repeat_min_count"] and (cv([t.amount for t in w]) or 0) <= cfg["repeat_max_cv"]:
                hit |= {t.txn_id for t in w}
        if hit:
            n_exp += 1
            w = [t for t in items if t.txn_id in hit]
            f = Finding(technique="T4 반복 패턴(비용)",
                        description=(f"같은 거래처·계정({w[0].account_name})에서 {cfg['repeat_window_days']}일 안에 "
                                     f"{len(w)}건이 유사 금액(변동계수 {cv([t.amount for t in w])})으로 반복"),
                        metrics={"count": len(w), "amount_cv": cv([t.amount for t in w]),
                                 "first": w[0].date.isoformat(), "last": w[-1].date.isoformat()})
            out += [(REPEAT_EXP, t, f) for t in w]
    # (매출) 매월 반복되는 정기 거래 (연간 계약·조건이 있을 수 있는 거래처)
    n_reg = 0
    for code, p in index.profiles["AR"].items():
        span = _months_between(p.first_date, p.last_date)
        coverage = len(p.active_months) / span
        if len(p.active_months) >= cfg["regular_min_months"] and coverage >= cfg["regular_min_coverage"]:
            n_reg += 1
            f = Finding(technique="T4 반복 패턴(매출)",
                        description=(f"{p.first_date}~{p.last_date} {span}개월 중 {len(p.active_months)}개월 거래 "
                                     f"(월 커버리지 {coverage:.0%}) — 정기 반복 거래"),
                        metrics={"active_months": len(p.active_months), "span_months": span,
                                 "coverage": round(coverage, 3)})
            out += [(MAJOR_CUST, t, f) for t in index.by_party["AR"][code]]
    return out, {"반복 비용 거래처": n_exp, "정기 반복 매출 거래처": n_reg}


# ── T5 완전성 검증 대상 (신규 거래처) ─────────────────────────────────
def new_counterparty_analysis(data: NormalizedData, index: LedgerIndex,
                              cfg: dict[str, Any]) -> tuple[list[tuple], dict]:
    q_start = index.closing - timedelta(days=cfg["new_party_window_days"] - 1)
    out = []
    for code, p in index.profiles["AR"].items():
        if not (p.first_date >= q_start or p.txn_count <= cfg["new_party_max_txns"]):
            continue
        perspective = NEW_FOREIGN if p.is_foreign else YE_SALE
        f = Finding(technique="T5 완전성 검증 대상",
                    description=(f"신규 거래처(첫 거래 {p.first_date}, 연간 {p.txn_count}건)"
                                 + (" · 해외" if p.is_foreign else "") + " — 증빙 완전성 확인 대상"),
                    metrics={"first_date": p.first_date.isoformat(), "txn_count": p.txn_count,
                             "is_foreign": bool(p.is_foreign)})
        out += [(perspective, t, f) for t in index.by_party["AR"][code]]
    return out, {"신규 거래처": len({t.counterparty_code for _, t, _ in out})}


# ── 참고: 벤포드 첫 자리 분포 ─────────────────────────────────────────
def benford_diagnostic(data: NormalizedData) -> dict[str, Any]:
    amounts = [t.amount for t in data.sales + data.expenses if t.amount > 0]
    first = Counter(int(str(a)[0]) for a in amounts)
    n = len(amounts)
    expected = {d: math.log10(1 + 1 / d) for d in range(1, 10)}
    mad = sum(abs(first.get(d, 0) / n - expected[d]) for d in range(1, 10)) / 9
    return {"표본 수": n, "MAD": round(mad, 4), "참고": "표본이 작아 후보 선정에는 쓰지 않음",
            "첫 자리 비율": {d: round(first.get(d, 0) / n, 3) for d in range(1, 10)}}


# ── 모집단 구성 ───────────────────────────────────────────────────────
PROCEDURES = [trend_analysis, cutoff_analysis, concentration_analysis, repeat_analysis, new_counterparty_analysis]

# 절차별로 3단계가 검색·확인할 자료 후보 (일반 절차 안내). 필수 여부는
# evidence_schema.REQUIRED_REQUIREMENTS가 결정하며, 이 목록만으로 Pending 처리하지 않는다.
PROCEDURE_DOCS: dict[str, list[str]] = {
    "T1 추세 분석": ["비용 계약서·견적서", "용역·작업 완료 확인서", "지출 승인 내역"],
    "T2 기간 집중도": ["출고·인도 증빙(출고지시서·운송장·인수증)", "매출 계약서의 인도조건", "결산 후 반품·취소 내역"],
    "T3 거래처 집중도": ["주요 고객 계약서(가격·할인 조건)", "거래처 잔액 확인서"],
    "T4 반복 패턴(비용)": ["용역·유지보수 계약서", "작업 완료 확인서", "지출 승인 내역(분할 여부)"],
    "T4 반복 패턴(매출)": ["연간 공급계약서(단가·수량·할인 조건)", "단가 결정 근거"],
    "T5 완전성 검증 대상": ["거래처 등록·신용 검토 자료", "계약서(인도조건)", "출고·선적 증빙"],
}


def build_population(data: NormalizedData, index: LedgerIndex, cfg: dict[str, Any]) -> Population:
    """분석 절차 결과를 관점 × 거래처 단위로 묶는다. 같은 단위에 여러 절차가 걸리면 근거를 모두 남긴다."""
    items: dict[tuple[str, str, str], PopulationItem] = {}
    diagnostics: dict[str, Any] = {}
    for proc in PROCEDURES:
        hits, diag = proc(data, index, cfg)
        diagnostics[proc.__name__] = diag
        for perspective, t, finding in hits:
            finding.docs = PROCEDURE_DOCS.get(finding.technique, [])
            key = (perspective, t.ledger, t.counterparty_code)
            item = items.get(key)
            if item is None:
                item = items[key] = PopulationItem(perspective=perspective, ledger=t.ledger,
                                                   counterparty_code=t.counterparty_code,
                                                   counterparty_name=t.counterparty_name, txn_ids=[], findings=[])
            if t.txn_id not in item.txn_ids:
                item.txn_ids.append(t.txn_id)
            if finding not in item.findings:
                item.findings.append(finding)
    diagnostics["benford"] = benford_diagnostic(data)
    for item in items.values():
        item.txn_ids.sort(key=lambda tid: (index.by_id[tid].date, tid))
    ordered = sorted(items.values(), key=lambda i: (i.perspective, i.ledger, i.counterparty_code))
    return Population(items=ordered, diagnostics=diagnostics)
