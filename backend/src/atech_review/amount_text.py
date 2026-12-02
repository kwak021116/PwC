"""원문에 단위를 붙여 적은 금액 ("600백만원", "11.25백만원", "1,100백만원", "3억원", "1억 2천만원").

1번(문서 해석)과 2번(값 출처 확인)이 원문 금액을 확인할 때 함께 쓴다. 숫자만 비교하면
"600백만원"을 600,000,000원으로 알아보지 못해 원문에 있는 금액을 없다고 거절한다.
"원"까지 붙은 표기만 금액으로 읽는다 ("3만개", "(단위: 백만원)" 머리글의 맨 숫자는 읽지 않는다).
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

_UNITS = {"천": 10**3, "만": 10**4, "십만": 10**5, "백만": 10**6, "천만": 10**7, "억": 10**8}
_NUMBER = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?"
_UNIT = r"(천만|백만|십만|억|만|천)"
# 앞 글자가 숫자·소수점이거나 "숫자," (천 단위 쉼표)이면 숫자의 중간이다. "60%,15백만원"의 쉼표는 구분자다.
_START = r"(?<![\d.])(?<!\d,)"
# "1억 2천만원"처럼 억 뒤에 작은 단위가 이어지는 표기
_COMPOUND = re.compile(rf"{_START}(\d+)\s*억\s*{_NUMBER}\s*(천만|백만|십만|만|천)\s*원")
_SINGLE = re.compile(rf"{_START}{_NUMBER}\s*{_UNIT}\s*원")


def _scaled(whole: str, fraction: str | None, unit: str) -> Decimal:
    return Decimal(whole.replace(",", "") + (f".{fraction}" if fraction else "")) * _UNITS[unit]


def unit_amounts(text: str) -> set[int]:
    """단위를 붙여 적은 금액을 원 단위 정수로 (원 미만이 남는 값은 뺀다)."""
    body = unicodedata.normalize("NFC", text)
    found: set[Decimal] = set()
    taken: list[tuple[int, int]] = []
    for m in _COMPOUND.finditer(body):
        found.add(Decimal(m[1]) * _UNITS["억"] + _scaled(m[2], m[3], m[4]))
        taken.append(m.span())
    for m in _SINGLE.finditer(body):
        if not any(a <= m.start() < b for a, b in taken):  # 복합 표기의 뒷부분만 따로 읽지 않는다
            found.add(_scaled(m[1], m[2], m[3]))
    return {int(v) for v in found if v == v.to_integral_value()}


def has_unit_amount(text: str, value: int) -> bool:
    return abs(value) in unit_amounts(text)
