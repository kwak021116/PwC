"""PDF를 페이지별 텍스트로 읽는다. 거래처 이름 비교용 정규화도 둔다."""

from __future__ import annotations

import unicodedata
from pathlib import Path

from pydantic import BaseModel, Field
from pypdf import PdfReader

_COMPANY_MARKS = ("주식회사", "㈜", "limited", "ltd", "incorporated", "inc", "company", "co")


class DocumentPage(BaseModel):
    page: int = Field(ge=1)
    text: str
    read_error: str | None = None


class DocumentRecord(BaseModel):
    file_name: str = Field(min_length=1)
    pages: list[DocumentPage] = Field(default_factory=list)
    read_error: str | None = None


def normalize_match_text(value: str) -> str:
    """이름 비교용: 회사 형태 표시(주식회사·Ltd 등)와 기호를 빼고 소문자로."""
    text = unicodedata.normalize("NFC", value).casefold()
    for mark in _COMPANY_MARKS:
        text = text.replace(mark, "")
    return "".join(char for char in text if char.isalnum())


def read_pdf(path: Path) -> DocumentRecord:
    file_name = unicodedata.normalize("NFC", path.name)
    try:
        reader = PdfReader(path)
    except Exception as exc:  # noqa: BLE001
        return DocumentRecord(file_name=file_name, read_error=f"PDF 열기 실패: {exc}")
    pages: list[DocumentPage] = []
    errors: list[str] = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            pages.append(DocumentPage(page=number, text=page.extract_text() or ""))
        except Exception as exc:  # noqa: BLE001
            message = f"{number}페이지 읽기 실패: {exc}"
            errors.append(message)
            pages.append(DocumentPage(page=number, text="", read_error=message))
    return DocumentRecord(file_name=file_name, pages=pages, read_error=" / ".join(errors) or None)
