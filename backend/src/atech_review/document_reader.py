"""PDF 증빙을 페이지별로 읽고 Screening 거래처와 연결한다."""

from __future__ import annotations

import unicodedata
from pathlib import Path

from pypdf import PdfReader

from .evidence_schema import DocumentPage, DocumentRecord

_COMPANY_MARKS = ("주식회사", "㈜", "limited", "ltd", "incorporated", "inc", "company", "co")


def normalize_match_text(value: str) -> str:
    text = unicodedata.normalize("NFC", value).casefold()
    for mark in _COMPANY_MARKS:
        text = text.replace(mark, "")
    return "".join(char for char in text if char.isalnum())


def read_pdf(path: Path) -> DocumentRecord:
    file_name = unicodedata.normalize("NFC", path.name)
    try:
        reader = PdfReader(path)
    except Exception as exc:  # noqa: BLE001
        return DocumentRecord(document_id=file_name, file_name=file_name, read_error=f"PDF 열기 실패: {exc}")
    pages: list[DocumentPage] = []
    errors: list[str] = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            pages.append(DocumentPage(page=number, text=page.extract_text() or ""))
        except Exception as exc:  # noqa: BLE001
            message = f"{number}페이지 읽기 실패: {exc}"
            errors.append(message)
            pages.append(DocumentPage(page=number, text="", read_error=message))
    return DocumentRecord(
        document_id=file_name, file_name=file_name, pages=pages, read_error=" / ".join(errors) or None
    )


def build_catalog(data_dir: Path) -> list[DocumentRecord]:
    return [read_pdf(path) for path in sorted(data_dir.glob("*.pdf"), key=lambda item: item.name)]


def link_documents(counterparty_name: str, catalog: list[DocumentRecord]) -> list[DocumentRecord]:
    party = normalize_match_text(counterparty_name)
    if len(party) < 3:
        return []
    linked: list[DocumentRecord] = []
    for document in catalog:
        stem = normalize_match_text(Path(document.file_name).stem)
        text = normalize_match_text(" ".join(page.text for page in document.pages))
        reasons = []
        if party in stem or stem in party:
            reasons.append("counterparty_name_in_filename")
        if party in text:
            reasons.append("counterparty_name_in_content")
        if reasons:
            linked.append(document.model_copy(update={"match_reasons": reasons}))
    return linked


def format_document_bundle(documents: list[DocumentRecord]) -> str:
    sections: list[str] = []
    for document in documents:
        sections.append(f"## {document.document_id}")
        for page in document.pages:
            sections.append(f"[page {page.page}]\n{page.text}")
    return "\n\n".join(sections)
