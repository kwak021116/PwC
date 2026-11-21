"""원문 대조: 인용·금액·율이 문서 원문에 실제로 있는지 본다 (LLM 없음)."""

from __future__ import annotations

import re
import unicodedata


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text)).casefold()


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


def has_value(text: str, value: int) -> bool:
    """금액·수량이 원문에 있는가. 천 단위 쉼표만 없애고 비교한다 (표의 다른 칸 숫자와 이어 붙이지 않는다)."""
    body = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFC", text))
    return re.search(rf"(?<![\d.]){abs(value)}(?![\d])", body) is not None


def has_rate(text: str, rate: float) -> bool:
    """율이 원문에 있는가 (3%, 3.0%, 0.03 등)."""
    pct = f"{rate * 100:.4f}".rstrip("0").rstrip(".")
    body = _compact(text)
    return f"{pct}%" in body or f"{pct}퍼센트" in body or f"{rate:g}" in body
