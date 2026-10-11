"""To-Be 2-1: 분석적 절차(Code) — 각 절차가 정의대로 동작하는지 성질로 검증한다 (거래처 이름을 쓰지 않음)."""

from datetime import timedelta

import pytest

from atech_review.analytics import (
    build_population,
    concentration_analysis,
    cutoff_analysis,
    new_counterparty_analysis,
    repeat_analysis,
    trend_analysis,
)
from atech_review.facts import cv


@pytest.fixture(scope="module")
def cfg(settings):
    return settings["screening"]["procedures"]


def test_cutoff_selects_exactly_last_days(data, index, cfg):
    hits, diag = cutoff_analysis(data, index, cfg)
    start = index.closing - timedelta(days=cfg["cutoff_days"] - 1)
    expected = {t.txn_id for t in data.sales if start <= t.date <= index.closing}
    assert {t.txn_id for _, t, _ in hits} == expected
    assert diag["거래 수"] == len(expected)


def test_concentration_takes_top_share_by_amount(data, index, cfg):
    hits, diag = concentration_analysis(data, index, cfg)
    parties = {t.counterparty_code for _, t, _ in hits}
    ranked = sorted(index.profiles["AR"].values(), key=lambda p: -p.total_amount)
    assert parties == {p.counterparty_code for p in ranked[:diag["상위 거래처 수"]]}


def test_repeat_expense_groups_are_similar_and_close(data, index, cfg):
    hits, _ = repeat_analysis(data, index, cfg)
    groups: dict = {}
    for _, t, f in hits:
        if f.technique.endswith("(비용)"):
            groups.setdefault((t.counterparty_code, t.account_name), []).append(t)
    assert groups
    for txns in groups.values():
        assert len(txns) >= cfg["repeat_min_count"]
        assert (cv([t.amount for t in txns]) or 0) <= cfg["repeat_max_cv"] + 1e-9


def test_regular_sales_meet_coverage(data, index, cfg):
    hits, _ = repeat_analysis(data, index, cfg)
    for _, _t, f in hits:
        if f.technique.endswith("(매출)"):
            assert f.metrics["coverage"] >= cfg["regular_min_coverage"]
            assert f.metrics["active_months"] >= cfg["regular_min_months"]


def test_new_counterparties_are_recent_or_single(data, index, cfg):
    hits, _ = new_counterparty_analysis(data, index, cfg)
    q_start = index.closing - timedelta(days=cfg["new_party_window_days"] - 1)
    for perspective, t, _ in hits:
        p = index.profiles["AR"][t.counterparty_code]
        assert p.first_date >= q_start or p.txn_count <= cfg["new_party_max_txns"]
        assert perspective == ("신규 해외거래" if p.is_foreign else "연말 고액매출")


def test_trend_flags_only_accounts_growing_faster_than_revenue(data, index, cfg):
    hits, diag = trend_analysis(data, index, cfg)
    rev = diag["매출액 증가율"]
    for _, _, f in hits:
        assert f.metrics["account_growth"] - rev > cfg["expense_growth_tolerance"]
        assert f.metrics["month_share"] > cfg["month_share_multiple"] / 12


def test_population_units_are_unique_and_traceable(data, index, cfg):
    pop = build_population(data, index, cfg)
    keys = [(i.perspective, i.ledger, i.counterparty_code) for i in pop.items]
    assert len(keys) == len(set(keys))
    for item in pop.items:
        assert item.findings and item.txn_ids
        assert all(index.by_id[t].counterparty_code == item.counterparty_code for t in item.txn_ids)
    assert "benford" in pop.diagnostics


def test_every_finding_has_standard_docs(data, index, settings):
    """3단계가 확인할 표준 자료는 절차 단위로 붙는다 (거래처와 무관)."""
    from atech_review.analytics import build_population
    pop = build_population(data, index, settings["screening"]["procedures"])
    assert all(f.docs for i in pop.items for f in i.findings)
