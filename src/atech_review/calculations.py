"""To-Be 4의 결정론적 집계·조건 비교·금액 산출 함수."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from .schema import Transaction


def _selected(transactions: list[Transaction], transaction_ids: list[str]) -> list[Transaction]:
    if len(transaction_ids) != len(set(transaction_ids)):
        raise ValueError("Case 거래 ID에 중복이 있습니다.")
    by_id = {transaction.txn_id: transaction for transaction in transactions}
    if len(by_id) != len(transactions):
        raise ValueError("원장에 중복 거래 ID가 있습니다.")
    missing = [txn_id for txn_id in transaction_ids if txn_id not in by_id]
    if missing:
        raise ValueError(f"원장에서 찾을 수 없는 거래 ID: {missing}")
    return [by_id[txn_id] for txn_id in transaction_ids]


def calculate_annual_rebate(
    transactions: list[Transaction],
    counterparty_code: str,
    contract_start_date: date,
    contract_end_date: date,
    threshold_krw: int,
    rate: Decimal,
) -> tuple[list[str], int, bool, int]:
    if contract_start_date > contract_end_date or threshold_krw < 0 or rate < 0:
        raise ValueError("계약기간·기준금액·비율이 올바르지 않습니다.")
    selected = [
        item
        for item in transactions
        if item.counterparty_code == counterparty_code and contract_start_date <= item.date <= contract_end_date
    ]
    total = sum(item.amount for item in selected)
    met = total > threshold_krw
    amount = Decimal(total) * rate if met else Decimal(0)
    if amount != amount.to_integral_value():
        raise ValueError("계산 결과에 원 미만 금액이 발생했습니다.")
    return [item.txn_id for item in selected], total, met, int(amount)


def calculate_cutoff_exposure(
    transactions: list[Transaction],
    transaction_ids: list[str],
    closing_date: date,
    condition_satisfied_date: date,
) -> tuple[list[str], bool, int]:
    selected = _selected(transactions, transaction_ids)
    flagged = [item for item in selected if item.date <= closing_date < condition_satisfied_date]
    return [item.txn_id for item in flagged], bool(flagged), sum(item.amount for item in flagged)


def calculate_maintenance_limit(
    transactions: list[Transaction],
    transaction_ids: list[str],
    limit_krw: int,
) -> tuple[list[str], int, bool]:
    if limit_krw < 0:
        raise ValueError("계약 한도금액은 음수일 수 없습니다.")
    selected = _selected(transactions, transaction_ids)
    total = sum(item.amount for item in selected)
    return [item.txn_id for item in selected], total, total <= limit_krw
