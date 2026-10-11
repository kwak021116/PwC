"""To-Be 1·2: Code 계산 (검색·집계·거래 비교·Tool). 판정은 하지 않는다."""

from atech_review.tools import ToolTracker, make_tools


def test_profiles_cover_all_counterparties(data, index):
    assert set(index.profiles["AR"]) == {t.counterparty_code for t in data.sales}
    assert set(index.profiles["AP"]) == {t.counterparty_code for t in data.expenses}
    for lg, txns in (("AR", data.sales), ("AP", data.expenses)):
        assert sum(p.total_amount for p in index.profiles[lg].values()) == sum(t.amount for t in txns)


def test_compare_without_history_says_so(index):
    single = next(code for code, p in index.profiles["AR"].items() if p.txn_count == 1)
    txn = index.by_party["AR"][single][0]
    text, ids = index.compare(txn.txn_id)
    assert "비교 대상 없음" in text and ids == [txn.txn_id]


def test_compare_with_history_reports_ratio(index):
    code = next(code for code, p in index.profiles["AR"].items() if p.txn_count >= 3)
    txn = index.by_party["AR"][code][-1]
    text, ids = index.compare(txn.txn_id)
    assert "대상/평균" in text and len(ids) == index.profiles["AR"][code].txn_count


def test_resolve_accepts_code_name_and_combined(index):
    code = next(iter(index.profiles["AR"]))
    name = index.profiles["AR"][code].counterparty_name
    for ref in (code, name, f"{name}({code})", f" {name} ({code}) "):
        assert index.resolve("AR", ref) == ("AR", code), ref
    assert index.resolve("AR", "없는 거래처") is None


def test_profile_tool_accepts_combined_label_and_records_call(index):
    code = next(iter(index.profiles["AR"]))
    name = index.profiles["AR"][code].counterparty_name
    tracker = ToolTracker()
    profile = next(t for t in make_tools(index, tracker, "t") if t.name == "counterparty_profile")
    out = profile.run(ledger="AR", counterparty_code=f"{name}({code})")
    assert f"연간 {index.profiles['AR'][code].txn_count}건" in out
    assert tracker.calls and tracker.calls[0].args["counterparty_code"] == code
