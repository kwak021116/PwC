"""문서 해석: 에이전트가 문서를 공통 형식(DocumentFacts)으로 옮기고, Code가 원문에 있는 값만 남긴다."""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from llm_runtime import ask_json, load_llm_settings

from ..config import PROJECT_ROOT, load_yaml
from ..document_reader import normalize_match_text, read_pdf
from ..matching_schema import DocumentFacts, DocumentLine

CACHE_DIR = PROJECT_ROOT / "cache" / "matching_docs"
Ask = Callable[..., tuple[dict[str, Any], float]]

_NULL_STR = {"type": ["string", "null"]}
_NULL_INT = {"type": ["integer", "null"]}
EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "kind": {"type": "string", "enum": ["contract", "evidence", "summary", "policy", "other"]},
        "title": _NULL_STR,
        "document_no": _NULL_STR,
        "issued_date": _NULL_STR,
        "counterparties": {"type": "array", "items": {"type": "string"}},
        "contract_nos": {"type": "array", "items": {"type": "string"}},
        "term_from": _NULL_STR,
        "term_to": _NULL_STR,
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string", "enum": ["transaction", "other"]},
                    "counterparty": _NULL_STR, "description": _NULL_STR, "amount": _NULL_INT,
                    "quantity": _NULL_INT, "date": _NULL_STR, "period_from": _NULL_STR, "period_to": _NULL_STR,
                },
                "required": ["kind", "counterparty", "description", "amount", "quantity", "date", "period_from",
                             "period_to"],
            },
        },
    },
    "required": ["kind", "title", "document_no", "issued_date", "counterparties", "contract_nos",
                 "term_from", "term_to", "lines"],
}


# ── 원문 대조 (형식과 무관한 값 비교) ─────────────────────────────────
def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text)).casefold()


def _digits(text: str) -> str:
    """숫자 사이의 쉼표·공백을 없앤 본문 (금액·수량 대조용)."""
    return re.sub(r"(?<=\d)[,\s](?=\d)", "", unicodedata.normalize("NFC", text))


def has_identifier(text: str, value: str) -> bool:
    return bool(value.strip()) and _compact(value) in _compact(text)


def has_number(text: str, value: int) -> bool:
    return re.search(rf"(?<![\d.]){abs(value)}(?![\d])", _digits(text)) is not None


def has_date(text: str, value: date) -> bool:
    body = _compact(text)
    y, m, d = value.year, value.month, value.day
    forms = {f"{y}{sep}{mm}{sep}{dd}" for sep in "-./" for mm in (f"{m:02d}", str(m)) for dd in (f"{d:02d}", str(d))}
    forms |= {f"{y}년{mm}월{dd}일" for mm in (f"{m:02d}", str(m)) for dd in (f"{d:02d}", str(d))}
    return any(f in body for f in forms)


_MONTH_EN = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
             "november", "december"]


def has_month(text: str, value: date) -> bool:
    """원문에 그 달이 적혀 있는가 ("3월", "2026년 3월", "2026-03", "2026.3", "March", "Mar")."""
    body = unicodedata.normalize("NFC", text)
    y, m = value.year, value.month
    patterns = [rf"(?<!\d){m}\s*월", rf"(?<!\d){y}\s*[-./]\s*0?{m}(?!\d)",
                r"(?i)(?<![a-z])" + _MONTH_EN[m - 1][:3] + r"(?![a-z])", r"(?i)(?<![a-z])" + _MONTH_EN[m - 1] + r"(?![a-z])"]
    return any(re.search(p, body) for p in patterns)


def _whole_months(start: date, end: date) -> bool:
    nxt = date(end.year + end.month // 12, end.month % 12 + 1, 1)
    return start.day == 1 and (nxt - end).days == 1 and start <= end


def has_name(text: str, name: str) -> bool:
    key = normalize_match_text(name)
    return len(key) >= 2 and key in normalize_match_text(text)


def find_txn_ids(text: str, txn_ids: Iterable[str]) -> list[str]:
    """원문에 그대로 적힌 원장 전표번호 (앞뒤가 영숫자가 아닌 자리에서만)."""
    tokens = set(re.findall(r"[0-9A-Za-z][0-9A-Za-z_\-]*[0-9A-Za-z]", unicodedata.normalize("NFC", text)))
    return sorted(t for t in txn_ids if t in tokens)


def find_ledger_parties(text: str, file_name: str, names: Iterable[str]) -> list[str]:
    """원장 거래처 이름 중 원문 또는 파일명에 나오는 것 (에이전트 출력과 무관하게 Code가 직접 찾는다)."""
    source = f"{text}\n{Path(file_name).stem}"
    return sorted(n for n in set(names) if has_name(source, n))


def _parse_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def verify_facts(raw: dict[str, Any], text: str, file_name: str, txn_ids: list[str],
                 party_names: Iterable[str] = ()) -> DocumentFacts:
    """에이전트 출력에서 원문(본문 + 파일명)에 없는 값을 버리고 DocumentFacts로 만든다."""
    source = f"{text}\n{Path(file_name).stem}"
    warnings: list[str] = []

    def keep_id(value: str | None, label: str) -> str | None:
        if value and not has_identifier(source, value):
            warnings.append(f"{label} '{value}' 원문에 없음")
            return None
        return value or None

    def keep_date(value: Any, label: str) -> date | None:
        parsed = _parse_date(value)
        if parsed and not has_date(source, parsed):
            warnings.append(f"{label} {parsed} 원문에 없음")
            return None
        return parsed

    def keep_period(item: dict[str, Any], i: int) -> tuple[date | None, date | None]:
        """기간: 날짜가 원문에 그대로 있거나, 달 단위 기간이면 시작·끝 달이 원문에 적혀 있어야 한다 ("1월분" → 1월 1일~31일)."""
        start, end = _parse_date(item.get("period_from")), _parse_date(item.get("period_to"))
        if start and end and _whole_months(start, end) and has_month(source, start) and has_month(source, end):
            return start, end
        return keep_date(start, f"{i}행 기간 시작"), keep_date(end, f"{i}행 기간 끝")

    contract_nos = [c for c in dict.fromkeys(raw.get("contract_nos") or []) if keep_id(c, "계약번호")]
    parties = []
    for name in dict.fromkeys(raw.get("counterparties") or []):
        if has_name(source, name):
            parties.append(name)
        else:
            warnings.append(f"거래처 '{name}' 원문에 없음")

    lines: list[DocumentLine] = []
    for i, item in enumerate(raw.get("lines") or [], start=1):
        amount, quantity = item.get("amount"), item.get("quantity")
        if amount is not None and not has_number(text, amount):
            warnings.append(f"{i}행 금액 {amount} 원문에 없음 → 행 제외")
            continue
        if quantity is not None and not has_number(text, quantity):
            warnings.append(f"{i}행 수량 {quantity} 원문에 없음")
            quantity = None
        party = item.get("counterparty")
        if party and not has_name(source, party):
            warnings.append(f"{i}행 거래처 '{party}' 원문에 없음")
            party = None
        period_from, period_to = keep_period(item, i)
        lines.append(DocumentLine(
            counterparty=party, description=item.get("description"), amount=amount, quantity=quantity,
            date=keep_date(item.get("date"), f"{i}행 날짜"), period_from=period_from, period_to=period_to,
            kind=item.get("kind") or "transaction",
        ))

    return DocumentFacts(
        file_name=file_name, kind=raw["kind"], title=raw.get("title"),
        document_no=keep_id(raw.get("document_no"), "문서번호"),
        issued_date=keep_date(raw.get("issued_date"), "작성일"),
        counterparties=parties, contract_nos=contract_nos,
        term_from=keep_date(raw.get("term_from"), "계약 시작일"), term_to=keep_date(raw.get("term_to"), "계약 종료일"),
        lines=lines, txn_ids=find_txn_ids(text, txn_ids),
        ledger_parties=find_ledger_parties(text, file_name, party_names), warnings=warnings,
    )


# ── 에이전트 호출 + 캐시 ──────────────────────────────────────────────
def _cache_key(pdf: Path, cfg: dict[str, Any]) -> str:
    s = load_llm_settings()
    parts = [hashlib.sha256(pdf.read_bytes()).hexdigest(), s.model, s.effort, str(cfg["prompts"]["version"]),
             hashlib.sha256(cfg["prompts"]["extract"].encode()).hexdigest()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def _extract_raw(pdf: Path, text: str, ids_found: int, cfg: dict[str, Any], ask: Ask) -> tuple[dict[str, Any], float]:
    note = (f"이 문서에서 원장 전표번호 {ids_found}개가 이미 확인되었다. 전표번호가 적힌 줄은 lines에 넣지 마라."
            if ids_found else "lines를 채워라.")
    prompt = f"파일명: {pdf.name}\n지시: {note}\n\n[문서 본문]\n{text[: cfg['max_document_chars']]}"
    return ask(cfg["prompts"]["extract"], prompt, EXTRACT_SCHEMA, "document_facts")


def interpret_document(
    pdf: Path, txn_ids: list[str], cfg: dict[str, Any], ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR,
    party_names: Iterable[str] = (),
) -> tuple[DocumentFacts, str, float]:
    """문서 1건 → (DocumentFacts, 원문, 이번 호출 비용). 같은 문서·설정이면 캐시를 쓴다 (비용 0)."""
    record = read_pdf(pdf)
    text = "\n".join(p.text for p in record.pages)
    name = record.file_name
    if record.read_error or not text.strip():
        reason = record.read_error or "텍스트를 추출할 수 없음 (스캔본 등)"
        return DocumentFacts(file_name=name, kind="other", read_error=reason), text, 0.0

    raw, usd = None, 0.0
    path = cache_dir / f"{_cache_key(pdf, cfg)}.json" if cache_dir else None
    if path and path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8"))
    if raw is None:
        try:
            raw, usd = _extract_raw(pdf, text, len(find_txn_ids(text, txn_ids)), cfg, ask)
        except Exception as exc:  # noqa: BLE001 — 호출 실패한 문서만 사람 검토로 (캐시에 남기지 않는다)
            return (DocumentFacts(file_name=name, kind="other", agent_error=f"문서 해석 실패 ({type(exc).__name__})",
                                  txn_ids=find_txn_ids(text, txn_ids),
                                  ledger_parties=find_ledger_parties(text, name, party_names)), text, 0.0)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_facts(raw, text, name, txn_ids, party_names), text, usd


def interpret_documents(
    data_dir: Path, txn_ids: list[str], ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR,
    max_workers: int | None = None, party_names: Iterable[str] = (),
) -> tuple[dict[str, DocumentFacts], dict[str, str], float]:
    """폴더의 PDF 전부 (하위 폴더 제외). 문서마다 LLM 호출 1번을 동시에. → ({파일: 해석}, {파일: 원문}, 총비용)"""
    party_names = sorted(set(party_names))
    cfg = load_yaml("matching.yaml")
    max_workers = max_workers or cfg["interpret_workers"]
    pdfs = sorted(data_dir.glob("*.pdf"), key=lambda p: p.name)
    by_name = {unicodedata.normalize("NFC", p.name): p for p in pdfs}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = {f.file_name: (f, t, u) for f, t, u in
                   pool.map(lambda p: interpret_document(p, txn_ids, cfg, ask, cache_dir, party_names), pdfs)}
        # 일시적 실패(과부하 등)로 해석하지 못한 문서만 한 번 더
        failed = [by_name[n] for n, (f, _, _) in results.items() if f.agent_error]
        for _ in range(cfg["interpret_retries"]):
            if not failed:
                break
            time.sleep(cfg["interpret_retry_wait_seconds"])
            for f, t, u in pool.map(lambda p: interpret_document(p, txn_ids, cfg, ask, cache_dir, party_names), failed):
                results[f.file_name] = (f, t, results[f.file_name][2] + u)
            failed = [by_name[n] for n, (f, _, _) in results.items() if f.agent_error]
    facts = {n: f for n, (f, _, _) in results.items()}
    texts = {n: t for n, (_, t, _) in results.items()}
    return facts, texts, sum(u for _, _, u in results.values())
