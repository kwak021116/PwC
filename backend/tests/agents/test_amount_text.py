"""단위를 붙여 적은 원문 금액 ("600백만원" 등)을 1번·2번 금액 확인이 알아보는지."""

import pytest

from atech_review.amount_text import unit_amounts
from atech_review.contract_review.source_text import has_value
from atech_review.matching.documents import has_number


@pytest.mark.parametrize("text,value", [
    ("총공급620백만원-반품20백만원=600백만원", 600_000_000),
    ("600백만원×1%=6백만원 매출차감", 6_000_000),
    ("지원11.25백만원=236.25백만원", 236_250_000),
    ("실적이1,100백만원 이상이면3%", 1_100_000_000),
    ("회수액 40 백만원 확률60%", 40_000_000),
    ("회수액40백만원 확률60%,15백만원 확률40%", 15_000_000),  # 앞의 쉼표는 구분자
    ("계약금 3억원", 300_000_000),
    ("총액 1억 2천만원", 120_000_000),
    ("선급 500만원", 5_000_000),
    ("보증금 45,000천원", 45_000_000),
])
def test_unit_amounts_read_as_won(text, value):
    assert has_value(text, value) and has_number(text, value)


def test_unit_amounts_do_not_over_read():
    assert unit_amounts("1억 2천만원") == {120_000_000}
    assert unit_amounts("1,100백만원") == {1_100_000_000}  # 천 단위 쉼표 뒤 100백만원을 따로 읽지 않는다  # 뒷부분 2천만원을 따로 읽지 않는다
    assert not has_value("(단위: 백만원) 매출 600", 600_000_000)  # 머리글 단위의 맨 숫자는 읽지 않는다
    assert not has_value("부품 3만개", 30_000)  # 원이 붙은 금액만
    assert unit_amounts("0.0005천원") == set()  # 0.5원처럼 원 미만이 남는 값은 금액으로 읽지 않는다
