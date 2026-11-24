"""분개 평가가 같은 금액·중복·반대 방향·다른 사례를 혼동하지 않는지 확인한다."""

from copy import deepcopy

from tools.evaluation.journal_entries import compare_entries


def fixture():
    entry = {"debit": "차변계정", "credit": "대변계정", "amount_krw": 47000}
    case = {"transaction_ids": ["X1"], "adjustments": [entry, dict(entry)]}
    adjustment = {
        "calc_id": "C1",
        "finding_id": "F1",
        "review_id": "unit",
        "txn_ids": ["X1"],
        "status": "done",
        "amount": 47000,
        "journal_entry": {"debit": "차변계정", "credit": "대변계정"},
    }
    review = {"reviews": [], "adjustments": [adjustment, {**deepcopy(adjustment), "calc_id": "C2", "finding_id": "F2"}]}
    return case, review


def test_identical_amounts_keep_journal_multiplicity():
    case, review = fixture()
    assert compare_entries(case, review)["exact_match"]
    review["adjustments"].pop()
    result = compare_entries(case, review)
    assert not result["exact_match"] and result["matched_count"] == 1 and result["missing"][0]["count"] == 1


def test_equal_amount_with_opposite_accounts_is_not_a_match():
    case, review = fixture()
    review["adjustments"][0]["journal_entry"] = {"debit": "대변계정", "credit": "차변계정"}
    result = compare_entries(case, review)
    assert result["matched_count"] == 1 and result["unexpected"]
    review["adjustments"][0]["amount"] = -47000
    assert compare_entries(case, review)["exact_match"]  # 음수 반대 분개는 같은 의미


def test_partially_overlapping_scope_cannot_count_as_correct_entry():
    case, review = fixture()
    review["adjustments"][0]["txn_ids"].append("Y1")
    result = compare_entries(case, review)
    assert result["out_of_scope"] == ["C1"] and result["matched_count"] == 1


def test_unstructured_and_unverified_adjustments_do_not_count_as_matches():
    case, review = fixture()
    review["adjustments"][0]["journal_entry"] = None
    review["adjustments"][1]["status"] = "review"
    result = compare_entries(case, review)
    assert result["unstructured"] == ["C1"] and result["matched_count"] == 0
