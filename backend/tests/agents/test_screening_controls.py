"""To-Be 2: Code 쪽 처리 (근거 사실 검산·판정 표·행 검산·Case 집계). LLM을 호출하지 않는다."""

import statistics

import pytest

from atech_review.analytics import build_population
from atech_review.claims import fact_check, verify_claim
from atech_review.schema import Claim, RowDecision, RowRecord
from atech_review.screening import build_rows, check_row, decided_by_code, finalize, load_checklist


def _multi(index):
    return next(c for c, p in index.profiles["AR"].items() if p.txn_count >= 3)


def _single(index):
    return next(c for c, p in index.profiles["AR"].items() if p.txn_count == 1)


@pytest.fixture(scope="module")
def population(data, index, settings):
    return build_population(data, index, settings["screening"]["procedures"])


# ── 근거 사실 검산 ────────────────────────────────────────────────────
def test_claim_days_and_amount_recomputed(index):
    code = _multi(index)
    t = index.by_party["AR"][code][-1]
    days = (index.closing - t.date).days
    assert verify_claim(Claim(type="days_to_closing", txn_id=t.txn_id, value=str(days)), index, "AR", code) is None
    assert verify_claim(Claim(type="days_to_closing", txn_id=t.txn_id, value=str(days + 30)), index, "AR", code)
    assert verify_claim(Claim(type="amount", txn_id=t.txn_id, value=f"{t.amount:,}원"), index, "AR", code) is None


def test_claim_counts_and_dates(index):
    code = _multi(index)
    p = index.profiles["AR"][code]
    ok = Claim(type="txn_count", counterparty_code=code, value=str(p.txn_count))
    assert verify_claim(ok, index, "AR", code) is None
    assert verify_claim(Claim(type="txn_count", counterparty_code=code, value="1"), index, "AR", code)
    first = Claim(type="first_date", counterparty_code=code, value=str(p.first_date))
    assert verify_claim(first, index, "AR", code) is None


def test_share_claim_accepts_fraction_or_percent(index):
    code = _single(index)
    share = index.profiles["AR"][code].share_of_ledger
    for value in (f"{share}", f"{share * 100:.2f}", f"{share * 100:.2f}%"):
        claim = Claim(type="share_of_ledger", counterparty_code=code, value=value)
        assert verify_claim(claim, index, "AR", code) is None
    assert verify_claim(Claim(type="share_of_ledger", counterparty_code=code, value="0.5"), index, "AR", code)


def test_same_field_count_recomputed(index):
    code = _multi(index)
    t = index.by_party["AR"][code][-1]
    n = sum(o.memo == t.memo for o in index.by_party["AR"][code] if o.txn_id != t.txn_id)
    ok = Claim(type="same_field_count", txn_id=t.txn_id, field="memo", value=str(n))
    assert verify_claim(ok, index, "AR", code) is None
    assert verify_claim(Claim(type="same_field_count", txn_id=t.txn_id, field="memo", value=str(n + 1)),
                        index, "AR", code)


def test_ratio_claim_rejected_without_other_txns(index):
    code = _single(index)
    t = index.by_party["AR"][code][0]
    err = verify_claim(Claim(type="amount_ratio_to_others", txn_id=t.txn_id, value="1.0"), index, "AR", code)
    assert err and "다른 거래가 없어" in err


def test_memo_quote_must_exist(index):
    code = next(c for c, ts in index.by_party["AR"].items() if any(t.memo for t in ts))
    t = next(t for t in index.by_party["AR"][code] if t.memo)
    assert verify_claim(Claim(type="field_value", txn_id=t.txn_id, field="memo", value=t.memo[:3]),
                        index, "AR", code) is None
    assert verify_claim(Claim(type="field_value", txn_id=t.txn_id, field="memo", value="원장에 없는 문구"),
                        index, "AR", code)


def test_claim_must_concern_row_counterparty(index):
    code, other = list(index.profiles["AR"])[:2]
    t = index.by_party["AR"][other][0]
    assert verify_claim(Claim(type="amount", txn_id=t.txn_id, value=str(t.amount)), index, "AR", code)


# ── 판정 표 ───────────────────────────────────────────────────────────
CHECKLIST = load_checklist()


def test_rows_cover_population_with_findings(population, index):
    rows = build_rows(population, index)
    assert len(rows) == len(population.items) == len({r.row_id for r in rows})
    for r in rows:
        assert r.findings and "분석 절차 [" in r.text and "평소 대비:" in r.text


# ── 사실 점검 (Code) ──────────────────────────────────────────────────
def test_fact_checks_by_code(index):
    """사실 점검은 Code가 원장에서 계산한다 (거래처 이름 없이 성질로 고른다)."""
    profiles = index.profiles["AR"]
    one = next(c for c, p in profiles.items() if len(p.active_months) == 1)
    many = next(c for c, p in profiles.items() if len(p.active_months) > 3)
    history = next(c for c in CHECKLIST if c["fact"] == "history")
    assert fact_check(history, [], index, "AR", one)
    assert fact_check(history, [], index, "AR", many) is None
    party = index.by_party["AR"][many]
    amounts = [t.amount for t in party]
    middle = next(t for t in party if min(amounts) < t.amount < max(amounts))
    amount = next(c for c in CHECKLIST if c["fact"] == "amount")
    assert fact_check(amount, [middle.txn_id], index, "AR", many) is None


def test_peer_variation_two_sided(index):
    """변동 정도는 같은 표의 다른 거래처 중앙값과 비교한다 (너무 작아도, 너무 커도 해당)."""
    peer = next(c for c in CHECKLIST if c["fact"] == "peer_variation")
    tol = peer["tolerance"]
    codes = [c for c, p in index.profiles["AR"].items() if p.txn_count >= 3]
    for code in codes:
        others = [("AR", c) for c in codes if c != code]
        median = statistics.median(index.variation("AR", c)[1] for _, c in others)
        ratio = index.variation("AR", code)[1] / median
        assert bool(fact_check(peer, [], index, "AR", code, others)) is (not 1 / tol <= ratio <= tol)
    assert fact_check(peer, [], index, "AR", codes[0], [("AR", c) for c in codes[1:3]]) is None  # 3곳 미만


def test_unexplainable_fact_decided_by_code(population, index):
    """설명할 수 없는 사실(prunable: false)이 있는 행만 Code가 확정하고, 나머지는 AI 가지치기 대상이다."""
    hard = {c["code"] for c in CHECKLIST if not c["prunable"]}
    for r in build_rows(population, index):
        assert decided_by_code(r, CHECKLIST) is bool(hard & set(r.facts))


# ── 가지치기 검산 ─────────────────────────────────────────────────────
def _ai_row(population, index):
    row = next(r for r in build_rows(population, index) if not decided_by_code(r, CHECKLIST) and not r.facts)
    return row, index.by_id[row.txn_ids[0]]


def test_prune_needs_verified_claim(population, index):
    row, t = _ai_row(population, index)
    good = Claim(type="amount", txn_id=t.txn_id, value=str(t.amount))
    assert check_row(RowDecision(row_id=row.row_id, fact="f", normal=True, claims=[good]), row, index) == []
    assert check_row(RowDecision(row_id=row.row_id, fact="f", normal=True), row, index)  # 근거 없이 제외 불가
    bad = Claim(type="amount", txn_id=t.txn_id, value="1")
    errs = check_row(RowDecision(row_id=row.row_id, fact="f", normal=True, claims=[bad]), row, index)
    assert any("검산 불일치" in e for e in errs)
    assert check_row(RowDecision(row_id=row.row_id, fact="f", normal=False), row, index) == []  # 남길 땐 근거 불필요


def test_prune_must_address_flagged_txn(population, index):
    """Code 점검이 특정 전표를 지적했으면, 제외 근거는 그 전표에 대한 것이어야 한다."""
    rows = [r for r in build_rows(population, index) if not decided_by_code(r, CHECKLIST)]
    row = next(r for r in rows if any(t in f for t in r.txn_ids for f in r.facts.values()) and len(r.txn_ids) > 1)
    flagged = next(t for t in row.txn_ids if any(t in f for f in row.facts.values()))
    other = next(t for t in row.txn_ids if t != flagged)
    def claim(t):
        return Claim(type="amount", txn_id=t, value=str(index.by_id[t].amount))
    assert check_row(RowDecision(row_id=row.row_id, fact="f", normal=True, claims=[claim(flagged)]), row, index) == []
    errs = check_row(RowDecision(row_id=row.row_id, fact="f", normal=True, claims=[claim(other)]), row, index)
    assert any("지적한 전표" in e for e in errs)


# ── Case 집계 (3단계 인계 형식) ────────────────────────────────────────
def test_finalize_builds_cases(population, data, ctx, index):
    rows = build_rows(population, index)
    code_row = next(r for r in rows if decided_by_code(r, CHECKLIST))
    ai_rows = [r for r in rows if not decided_by_code(r, CHECKLIST)][:3]
    keep, prune, failed = ai_rows
    t = index.by_id[prune.txn_ids[0]]
    records = [RowRecord(row=code_row, decided_by="Code"),
               RowRecord(row=keep, decided_by="AI", decision=RowDecision(row_id=keep.row_id, fact="k", normal=False)),
               RowRecord(row=prune, decided_by="AI", decision=RowDecision(
                   row_id=prune.row_id, fact="p", normal=True,
                   claims=[Claim(type="amount", txn_id=t.txn_id, value=str(t.amount))])),
               RowRecord(row=failed, decided_by="AI", errors=["e"])]
    result = finalize(population, records, ctx, data, index)

    by_code = {(c.perspective, c.counterparty_code): c for c in result.cases}
    case = by_code[(code_row.perspective, code_row.counterparty_code)]
    assert case.decided_by == "Code" and case.facts == code_row.facts and case.review_priority == "High"
    assert case.txn_ids == code_row.txn_ids and case.transactions[0].source == index.by_id[case.txn_ids[0]].source
    assert case.docs_to_check and all(d in case.docs_to_check for f in code_row.findings for d in f.docs)
    assert by_code[(keep.perspective, keep.counterparty_code)].selection_reason == "k"
    assert [(n.perspective, n.counterparty_code) for n in result.not_selected] == [(prune.perspective,
                                                                                   prune.counterparty_code)]
    assert by_code[(failed.perspective, failed.counterparty_code)].judgment_failed  # 검산 실패는 제외하지 않음
    assert result.stats["population_units"] == len(population.items)
