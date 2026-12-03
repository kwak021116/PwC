"""문서 해석: 에이전트가 문서를 공통 형식(DocumentFacts)으로 옮기고, Code가 원문에 있는 값만 남긴다."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from llm_runtime import ask_json, load_llm_settings

from ..amount_text import has_unit_amount
from ..config import PROJECT_ROOT, load_yaml
from ..document_reader import normalize_match_text, read_pdf
from ..matching_schema import DocumentFacts, DocumentLine

CACHE_DIR = PROJECT_ROOT / "cache" / "matching_docs"
DOCUMENT_FACTS_VERSION = 3  # 행과 공통 머리글의 근거를 분리. 이전 해석 캐시를 재사용하지 않는다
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
                    "kind": {"type": "string", "enum": ["transaction", "accounting_state", "contract_term", "other"]},
                    "counterparty": _NULL_STR, "description": _NULL_STR, "amount": _NULL_INT,
                    "quantity": _NULL_INT, "date": _NULL_STR, "period_from": _NULL_STR, "period_to": _NULL_STR,
                    "contract_no": _NULL_STR, "scope_year": _NULL_INT, "scope_quote": _NULL_STR,
                    "scope_context": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["kind", "counterparty", "description", "amount", "quantity", "date", "period_from",
                             "period_to", "contract_no", "scope_year", "scope_quote", "scope_context"],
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
    """천 단위 구분만 없앤다. 줄바꿈·별도 셀의 숫자를 합치지 않는다."""
    return re.sub(r"(?<=\d)[, \t\u00a0\u202f]+(?=\d{3}(?!\d))", "", unicodedata.normalize("NFC", text))


def has_identifier(text: str, value: str) -> bool:
    return bool(value.strip()) and _compact(value) in _compact(text)


def has_number(text: str, value: int) -> bool:
    """원문에 그 숫자가 있는가. "600백만원"처럼 단위를 붙여 적은 금액도 원 단위로 읽어 비교한다."""
    return re.search(rf"(?<![\d.]){abs(value)}(?![\d])", _digits(text)) is not None or has_unit_amount(text, value)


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
    if any(re.search(p, body) for p in patterns):
        return True
    # '1~11월', '1월~11월'처럼 앞 달의 단위가 생략된 기간도 검증한다.
    ranges = re.finditer(r"(?<!\d)(\d{1,2})\s*(?:월\s*)?[~～–—-]\s*(\d{1,2})\s*월", body)
    return any(1 <= int(r[1]) <= m <= int(r[2]) <= 12 for r in ranges)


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


def closing_year(contexts: list[str]) -> tuple[int | None, list[str]]:
    """기장 조회 기준과 이후 수정 여부 확인일을 분리한다. 서로 다른 실제 기준연도는 추정하지 않는다."""
    clauses = [c.strip() for text in contexts
               for c in re.split(r"(?<!\d)\.|[;\n]", text.replace("\n", " ")) if c.strip()]
    scope = []
    for clause in clauses:
        if not re.search(r"마감|결산|기준일|기장|계정|as\s+(?:of|at)|closing", clause, re.I):
            continue
        if re.search(r"(?:추가|수정|조정).{0,30}(?:없|미발생)|작성일|발행일|자료기준일", clause):
            continue
        scope.append(clause)
    years = set(re.findall(r"(?<!\d)(\d{4})(?=\s*년|[-./]\d)", "\n".join(scope)))
    return (int(next(iter(years))) if len(years) == 1 else None), scope


_GENERIC = {"당기", "전기", "추가기록", "추가", "기록", "반영", "기장", "관련", "내용", "합계", "잔액", "금액", "확인"}


def _preceding_party(text: str, quote: str, parties: list[str]) -> tuple[str, str] | None:
    """거래처·계약번호 없는 기장 상태 행이 바로 위 행(최대 4줄 위)의 거래처 행에 이어지는가.

    표에서 "새롬전력시스템 / 본사 UPS"(거래처 행) 다음 줄의 "본사 UPS 증설 / 당기 추가기록"처럼, 위 행과 같은 대상
    단어(UPS 등)를 함께 쓸 때만 그 거래처를 이어받는다 → (거래처, 그 행 원문). 거래처가 둘 이상 보이면 이어받지 않는다."""
    first = next((ln.strip() for ln in quote.splitlines() if ln.strip()), "")
    if not first or not parties:
        return None
    lines = text.splitlines()
    at = next((k for k, ln in enumerate(lines) if ln.strip() == first), None)
    if at is None:
        return None
    words = lambda t: {w for w in re.findall(r"[0-9A-Za-z가-힣]{2,}", t) if w not in _GENERIC}  # noqa: E731
    for back in lines[max(0, at - 4):at][::-1]:
        named = [p for p in parties if has_name(back, p)]
        if not named:
            continue
        if len(named) == 1 and "/" in back and words(back) & words(first) - {named[0]}:
            return named[0], back.strip()
        return None
    return None


def contract_bases(contract_nos: Iterable[str]) -> list[str]:
    """변경·부속 약정 번호(원계약 번호 + "-R", "-AM1" 같은 짧은 꼬리)를 원계약 하나로 센다 → 원계약 번호 목록."""
    nos = list(dict.fromkeys(contract_nos))
    return [no for no in nos
            if not any(no != base and re.fullmatch(re.escape(base) + r"[-_ ][A-Za-z0-9]{1,6}", no) for base in nos)]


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
    bases = contract_bases(contract_nos)  # 원계약과 그 변경·부속 약정은 한 계약
    parties = []
    for name in dict.fromkeys(raw.get("counterparties") or []):
        if has_name(source, name):
            parties.append(name)
        else:
            warnings.append(f"거래처 '{name}' 원문에 없음")

    # 공통 범위의 인용은 첫 번째 명세 행보다 앞에 있는 원문으로 제한한다.
    body = _compact(text)
    row_positions = [body.find(_compact(r["scope_quote"])) for r in raw.get("lines", [])
                     if r.get("scope_quote") and has_identifier(text, r["scope_quote"])]
    first_row = min(row_positions, default=0)
    known_parties = sorted(set(party_names)) or parties
    source_parties = {normalize_match_text(p) for p in known_parties if has_name(text, p)}
    single_subject = len(row_positions) == 1 and len(source_parties) == 1 and len(bases) <= 1
    lines: list[DocumentLine] = []
    for i, item in enumerate(raw.get("lines") or [], start=1):
        kind = item.get("kind") or "transaction"
        if kind == "transaction" and find_txn_ids(item.get("scope_quote") or "", find_txn_ids(text, txn_ids)):
            continue  # 원문 전표번호로 이미 연결하는 행. 중복 추출된 행을 다시 검색·재추출하지 않는다.
        scope_errors = []
        amount, quantity = item.get("amount"), item.get("quantity")
        if amount is not None and not has_number(text, amount):
            if kind not in {"accounting_state", "contract_term"}:
                warnings.append(f"{i}행 금액 {amount} 원문에 없음 → 행 제외")
                continue
            scope_errors.append("기장 금액을 원문에서 확인할 수 없음")
            amount = None
        quote = item.get("scope_quote")
        if (kind in {"accounting_state", "contract_term"} and amount is not None
                and quote and has_identifier(text, quote) and not has_number(quote, amount)):
            # 원문 다른 행의 금액("수취액 전액"이 가리키는 금액 등)을 붙인 경우. 금액만 버리고 행의 적용 범위는 계속 검증한다.
            warnings.append(f"{i}행 금액 {amount}이 행의 인용에 없음 → 금액 제외")
            amount = None
        if quantity is not None and not has_number(text, quantity):
            warnings.append(f"{i}행 수량 {quantity} 원문에 없음")
            quantity = None
        party = item.get("counterparty")
        inherited = None  # 바로 위 행에서 이어받은 거래처의 그 행 원문
        if not party and not item.get("contract_no") and kind == "accounting_state":
            if found := _preceding_party(text, item.get("scope_quote") or "", known_parties):
                party, inherited = found
        if party and not has_name(source, party):
            warnings.append(f"{i}행 거래처 '{party}' 원문에 없음")
            if kind in {"accounting_state", "contract_term"}:
                scope_errors.append("대상 거래처를 원문에서 확인할 수 없음")
            party = None
        period_from, period_to = keep_period(item, i)
        contexts = []
        for context in dict.fromkeys(item.get("scope_context") or []):
            pos = body.find(_compact(context)) if context.strip() else -1
            if pos < 0 or (pos + len(_compact(context)) > first_row and not single_subject):
                scope_errors.append("적용 머리글의 인용을 명세 앞 원문에서 확인할 수 없음")
            else:
                contexts.append(context)
        contract = item.get("contract_no")
        if (not contract and kind in {"accounting_state", "contract_term"} and len(bases) == 1
                and any(has_identifier(c, bases[0]) for c in contexts)):
            contract = bases[0]  # 계약 하나(변경·부속 약정 포함)만 적힌 공통 머리글의 계약번호를 이어받는다
        year = item.get("scope_year")
        if year is not None and (not isinstance(year, int) or not 1 <= year <= 9999):
            scope_errors.append("적용 연도의 형식·범위가 잘못됨")
            year = None
        if kind == "accounting_state":
            # 검증된 적용 머리글의 결산 기준일을 구조화 필드에도 보존한다. 작성일·다른 행에서는 상속하지 않는다.
            inferred_year, _ = closing_year(contexts)
            row_years = set(re.findall(r"(?<!\d)(\d{4})(?=\s*년|[-./]\d)", quote or ""))
            if year is None and inferred_year and (not row_years or row_years == {str(inferred_year)}):
                year = inferred_year
            elif inferred_year and year is not None and year != inferred_year and str(year) not in row_years:
                scope_errors.append("적용 연도가 기장 조회 기준연도와 다름")
        if kind in {"accounting_state", "contract_term"}:
            if not party and not contract:
                scope_errors.append("기장 상태의 대상 계약·거래처 근거 필요")
            if not contract and year is None and not (period_from and period_to):
                scope_errors.append("기장 상태의 적용 연도·기간 또는 계약번호를 머리글과 행에서 확인해야 함")
        if kind in {"accounting_state", "contract_term"} or quote:
            # 금액의 크기로 상태를 분류하지 않는다. 적용 대상은 행의 원문 인용으로 검증한다.
            if ((item.get("period_from") and period_from is None)
                    or (item.get("period_to") and period_to is None)):
                scope_errors.append("명시한 적용 기간을 원문에서 확인할 수 없음")
            if not quote or not has_identifier(text, quote):
                scope_errors.append("적용 범위·상태의 원문 인용을 확인할 수 없음")
            header = "\n".join([*contexts, *([inherited] if inherited else [])])
            scope_source = f"{quote or ''}\n{header}"
            if party and (not quote or not has_name(quote, party)):
                if not inherited and (len(source_parties) != 1 or not has_name(header, party)):
                    scope_errors.append("행 또는 단일 거래처 공통 머리글에 대상 거래처가 없음")
            if contract and (not quote or not has_identifier(quote, contract)):
                if len(bases) > 1 or not has_identifier(header, contract):
                    scope_errors.append("행 또는 단일 계약 공통 머리글에 적용 계약번호가 없음")
            if year is not None and not re.search(rf"(?<!\d){year}(?!\d)", scope_source):
                scope_errors.append("행 또는 공통 머리글에 적용 연도가 없음")
            row_years = set(re.findall(r"(?<!\d)(\d{4})(?=\s*년|[-./]\d)", quote or ""))
            if year is not None and row_years and str(year) not in row_years:
                scope_errors.append("행의 명시 연도와 적용 연도가 충돌함")
            if amount is not None and (not quote or not has_number(quote, amount)):
                scope_errors.append("행의 인용에 기장 금액이 없음")
            for endpoint in (period_from, period_to):
                if endpoint and not (has_date(scope_source, endpoint) or has_month(scope_source, endpoint)):
                    scope_errors.append("행의 인용에 적용 기간이 없음")
                    break
                if endpoint and not re.search(rf"(?<!\d){endpoint.year}(?!\d)", scope_source):
                    scope_errors.append("행 또는 공통 머리글에 기간의 적용 연도가 없음")
                    break
        if scope_errors:
            warnings.append(f"{i}행 상태 범위 검증 실패: " + "; ".join(scope_errors))
        lines.append(DocumentLine(
            counterparty=party, description=item.get("description"), amount=amount, quantity=quantity,
            date=keep_date(item.get("date"), f"{i}행 날짜"), period_from=period_from, period_to=period_to,
            kind=kind, contract_no=keep_id(contract, f"{i}행 계약번호"), scope_year=year,
            scope_quote=quote, scope_context=contexts, scope_error="; ".join(scope_errors) or None,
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
    parts = [str(DOCUMENT_FACTS_VERSION), hashlib.sha256(pdf.read_bytes()).hexdigest(), s.model, s.effort,
             str(cfg["prompts"]["version"]),
             hashlib.sha256(cfg["prompts"]["extract"].encode()).hexdigest()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def _extract_raw(pdf: Path, text: str, ids_found: int, cfg: dict[str, Any], ask: Ask,
                 feedback: list[str] | None = None) -> tuple[dict[str, Any], float]:
    note = (f"이 문서에서 원장 전표번호 {ids_found}개가 이미 확인되었다. 전표번호가 적힌 줄은 lines에 넣지 마라."
            if ids_found else "lines를 채워라.")
    prompt = f"파일명: {pdf.name}\n지시: {note}\n\n[문서 본문]\n{text[: cfg['max_document_chars']]}"
    if feedback:
        prompt += ("\n\n[이전 추출의 원문 검증 실패]\n" + "\n".join(feedback)
                   + "\n원문을 다시 확인해 전체 결과를 재추출하라. 인용을 수정해 쓰지 말고 정확히 복사하라."
                   + " 근거가 없으면 값을 추론하지 말고 null로 두며, 불명확한 실제 기장 상태 행 자체를 누락하지 마라.")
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
    cached = raw
    if raw is None:
        try:
            raw, usd = _extract_raw(pdf, text, len(find_txn_ids(text, txn_ids)), cfg, ask)
        except Exception as exc:  # noqa: BLE001 — 호출 실패한 문서만 사람 검토로 (캐시에 남기지 않는다)
            return (DocumentFacts(file_name=name, kind="other", agent_error=f"문서 해석 실패 ({type(exc).__name__})",
                                  txn_ids=find_txn_ids(text, txn_ids),
                                  ledger_parties=find_ledger_parties(text, name, party_names)), text, 0.0)
    facts = verify_facts(raw, text, name, txn_ids, party_names)
    for _ in range(cfg.get("validation_retries", 0)):
        failures = [f"{i}행: {line.scope_error}" for i, line in enumerate(facts.lines, 1) if line.scope_error]
        if not failures:
            break
        try:
            candidate, cost = _extract_raw(pdf, text, len(facts.txn_ids), cfg, ask, failures)
            usd += cost
            checked = verify_facts(candidate, text, name, txn_ids, party_names)
            # 재추출이 검토 대상을 지우는 방식으로 성공한 것처럼 보이지 않게 한다.
            scoped = {"accounting_state", "contract_term"}
            previous_states = sum(line.kind in scoped for line in facts.lines)
            next_states = sum(line.kind in scoped for line in checked.lines)
            if next_states < previous_states:
                facts.warnings.append("재추출에서 기장 상태 행 수가 감소해 기존 결과를 유지함")
                break
            def valid_scopes(document):
                return Counter((line.kind, line.counterparty, line.contract_no, line.scope_year,
                                line.period_from, line.period_to, line.amount)
                               for line in document.lines if line.kind in scoped and not line.scope_error)
            if valid_scopes(facts) - valid_scopes(checked):
                facts.warnings.append("재추출에서 이미 검증된 적용 범위가 사라져 기존 결과를 유지함")
                break
            raw, facts = candidate, checked
        except Exception as exc:  # noqa: BLE001 — 검증 실패 행을 보존한 채 사람 검토로 남긴다
            facts.warnings.append(f"원문 검증 재추출 실패 ({type(exc).__name__})")
            break
    if path and not facts.agent_error and raw is not cached:  # 새로 추출했거나 재추출로 바뀐 경우만 쓴다
        _write_atomic(path, json.dumps(raw, ensure_ascii=False, indent=2))
    return facts, text, usd


def _write_atomic(path: Path, text: str) -> None:
    """임시 파일에 쓴 뒤 바꿔 넣는다. 같은 문서를 동시에 읽는 다른 실행(웹 서버·CLI)이 쓰다 만 파일을 읽지 않게."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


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
