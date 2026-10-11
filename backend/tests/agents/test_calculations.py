from datetime import date
from decimal import Decimal

from atech_review.calculations import calculate_annual_rebate, calculate_cutoff_exposure
from atech_review.schema import SourceRef, Transaction
from atech_review.stage4 import _rate


def _sale(txn_id: str, when: date, amount: int) -> Transaction:
    return Transaction(
        txn_id=txn_id,
        ledger="AR",
        date=when,
        counterparty_code="X001",
        counterparty_name="테스트 거래처",
        amount=amount,
        source=SourceRef(file="sales.xlsx", sheet="sales", row=2),
    )


def test_annual_rebate_uses_full_contract_period_and_strict_threshold():
    sales = [_sale("AR-1", date(2026, 1, 1), 50), _sale("AR-2", date(2026, 12, 31), 50)]
    _, total, met, amount = calculate_annual_rebate(
        sales, "X001", date(2026, 1, 1), date(2026, 12, 31), 100, Decimal("0.1")
    )
    assert (total, met, amount) == (100, False, 0)


def test_stage4_normalizes_percent_points_and_ratio_rates():
    assert _rate(3, "percent") == Decimal("0.03")
    assert _rate(0.03, "ratio") == Decimal("0.03")

    _, total, met, amount = calculate_annual_rebate(
        [_sale("AR-1", date(2026, 12, 31), 5_800_000_000)],
        "X001",
        date(2026, 1, 1),
        date(2026, 12, 31),
        5_000_000_000,
        _rate(3, "percent"),
    )
    assert (total, met, amount) == (5_800_000_000, True, 174_000_000)


def test_stage4_rejects_unknown_or_out_of_range_rate_units():
    import pytest

    with pytest.raises(ValueError, match="단위를 확인"):
        _rate(3, "unknown")
    with pytest.raises(ValueError, match="0과 1 사이"):
        _rate(300, "percent")


def test_cutoff_includes_only_transactions_before_closing_and_before_condition_date():
    sales = [_sale("AR-1", date(2026, 12, 31), 70), _sale("AR-2", date(2027, 1, 1), 30)]
    ids, met, amount = calculate_cutoff_exposure(sales, ["AR-1", "AR-2"], date(2026, 12, 31), date(2027, 1, 3))
    assert (ids, met, amount) == (["AR-1"], True, 70)


def test_handoff_preserves_stage4_normalized_rate():
    from types import SimpleNamespace

    import pytest

    from atech_review.calculation_schema import CalculationInput, CalculationResult
    from atech_review.integration_handoff import _calculation_input

    transaction = _sale("AR-1", date(2026, 12, 31), 5_800_000_000)
    case = SimpleNamespace(case_id="SCR-TEST", transactions=[transaction])
    evidence = SimpleNamespace(
        processing_status="Completed",
        evidence_status="Sufficient",
        review_type="annual_rebate",
        findings=[
            SimpleNamespace(fact_name="rate", value=3, unit="percent"),
            SimpleNamespace(fact_name="threshold_krw", value=5_000_000_000, unit="KRW"),
        ],
    )
    result = CalculationResult(
        case_id="SCR-TEST",
        counterparty_code="X001",
        counterparty_name="테스트 거래처",
        review_type="annual_rebate",
        processing_status="Completed",
        method="calculate_annual_rebate",
        inputs=[
            CalculationInput(name="rate", value=0.03, unit="ratio", source_fact_name="rate", document_id="test.pdf")
        ],
        formula="annual_sales * rate",
        condition_met=True,
        calculated_amount_krw=174_000_000,
        result_label="리베이트 산출금액",
        source_transaction_ids=["AR-1"],
        source_document_ids=["test.pdf"],
    )
    converted = _calculation_input(case, evidence, result, {"rate": ["E1"], "threshold_krw": ["E2"]})
    assert converted.results[0].inputs["rate"] == 0.03
    assert converted.results[0].result == 174_000_000
    result.inputs[0].value = 0.04
    with pytest.raises(ValueError, match="적용 비율이 다릅니다"):
        _calculation_input(case, evidence, result, {"rate": ["E1"], "threshold_krw": ["E2"]})
