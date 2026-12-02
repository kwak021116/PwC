"""원문 대조: 인용·금액·율이 문서 원문에 실제로 있는지 본다 (LLM 없음)."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from ..amount_text import has_unit_amount


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text)).casefold()


def without_inserted_labels(quote: str) -> str:
    """표의 항목명과 값 사이에 인용자가 넣은 콜론을 공백으로 바꾼다 (숫자 사이의 콜론은 시각 등이므로 둔다).

    글자·숫자는 바꾸지 않는다. 이 형태로 찾은 인용은 원문 구간으로 바꿔 저장해야 한다 (source_quote)."""
    return re.sub(r"\s*[:：]\s*(?!\d)|(?<!\d)\s*[:：]\s*", " ", quote)


def find_quote(quote: str, pages: dict[int, str], page: int | None) -> int | None:
    """인용이 실제로 있는 페이지. 에이전트가 적은 페이지를 먼저 보고, 없으면 다른 페이지에서 찾는다."""
    key = _compact(quote)
    if len(key) < 4:
        return None
    order = ([page] if page in pages else []) + [p for p in pages if p != page]
    return next((p for p in order if key in _compact(pages[p])), None)


def quote_fragments(quote: str, pages: dict[int, str], page: int | None) -> tuple[int, list[str]] | None:
    """인용을 구분 기호(; / | 줄바꿈, 쉼표+공백)로 나눠, 모든 조각이 한 페이지에 있으면 → (페이지, 조각들)."""
    parts = [p.strip() for p in re.split(r"[;|/\n]+|,\s+", quote) if len(_compact(p)) >= 4]
    if len(parts) < 2:
        return None
    order = ([page] if page in pages else []) + [p for p in pages if p != page]
    for p in order:
        body = _compact(pages[p])
        if all(_compact(part) in body for part in parts):
            return p, parts
    return None


def source_quote(quote: str, pages: dict[int, str], page: int | None) -> str | None:
    """인용을 실제 원문 구간으로 복원한다. 짧은 숫자도 생략하지 않고 원문 순서로 확인한다."""
    order = ([page] if page in pages else []) + [p for p in pages if p != page]
    fragments = [p.strip() for p in re.split(r"[;|/\n]+|,\s+", quote) if p.strip()]
    for p in order:
        original = unicodedata.normalize("NFC", pages[p])
        indexed = [(folded, i) for i,c in enumerate(original) if not c.isspace() for folded in c.casefold()]
        body = "".join(c for c,_ in indexed)
        key = _compact(quote)
        at = body.find(key) if key else -1
        if at >= 0:
            return original[indexed[at][1]:indexed[at+len(key)-1][1]+1]
        if len(fragments) < 2:
            continue
        cursor, start = 0, None
        for fragment in fragments:
            key = _compact(fragment)
            at = body.find(key,cursor)
            if at < 0:
                start = None
                break
            start = at if start is None else start
            cursor = at+len(key)
        if start is not None:
            span = original[indexed[start][1]:indexed[cursor-1][1]+1]
            if len(span) <= max(512,4*len(quote)):
                return span
    return None


def has_value(text: str, value: int) -> bool:
    """금액·수량이 원문에 있는가. 천 단위 쉼표만 없애고 비교한다 (표의 다른 칸 숫자와 이어 붙이지 않는다).
    "600백만원"처럼 단위를 붙여 적은 금액도 원 단위로 읽어 비교한다."""
    body = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFC", text))
    return re.search(rf"(?<![\d.]){abs(value)}(?![\d])", body) is not None or has_unit_amount(text, value)


def has_rate(text: str, rate: float) -> bool:
    """율이 원문에 있는가 (3%, 3.0%, 0.03 등)."""
    target = Decimal(str(rate))
    for match in re.finditer(r"(?<![\d.])([+-]?(?:\d+(?:\.\d+)?|\.\d+))(?![\d.])\s*(%|퍼센트)?", text):
        number = Decimal(match[1]) / (100 if match[2] else 1)
        if number == target:
            return True
    return False
