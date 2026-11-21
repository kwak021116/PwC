"""원장 거래 구조 (0번이 만들고 1·2번이 쓴다).

모든 거래는 txn_id(전표번호)와 source(파일·시트·행)를 끝까지 유지한다.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

Ledger = Literal["AR", "AP"]  # AR=매출원장, AP=비용원장


class SourceRef(BaseModel):
    file: str
    sheet: str
    row: int  # Excel 행 번호 (1부터)


class Transaction(BaseModel):
    txn_id: str
    ledger: Ledger
    date: date
    counterparty_code: str
    counterparty_name: str
    amount: int  # 공급가액 (원)
    memo: str | None = None
    contract_no: str | None = None  # 원장에 계약번호 열이 있을 때만 (1번 매칭의 근거)
    # 매출원장 전용
    country: str | None = None
    is_foreign: bool | None = None
    item_code: str | None = None
    item_name: str | None = None
    quantity: int | None = None
    unit_price: int | None = None
    ship_date: date | None = None
    # 비용원장 전용
    account_code: str | None = None
    account_name: str | None = None
    source: SourceRef
