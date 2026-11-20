"""문서 읽기: 에이전트가 계약 조건·이행 사건을 공통 형식으로 옮기고, Code가 원문에 있는 것만 남긴다."""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from llm_runtime import ask_json, load_llm_settings

from ..config import PROJECT_ROOT, load_yaml
from ..contract_review_schema import ContractTerm, DocumentReading, EvidenceEvent, Quote
from ..document_reader import read_pdf
from ..matching.documents import Ask, has_date

CACHE_DIR = PROJECT_ROOT / "cache" / "contract_review_docs"

_S = {"type": ["string", "null"]}
_I = {"type": ["integer", "null"]}
_N = {"type": ["number", "null"]}
_TRIGGERS = ["order", "shipment", "delivery", "acceptance", "completion", "service_period", "progress", "other"]


def _enum(values: list[str]) -> dict[str, Any]:
    return {"type": ["string", "null"], "enum": [*values, None]}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": props, "required": list(props)}


READ_SCHEMA: dict[str, Any] = _obj({
    "terms": {"type": "array", "items": _obj({
        "category": {"type": "string", "enum": ["recognition", "consideration", "period", "right_obligation", "other"]},
        "summary": {"type": "string"},
        "trigger": _enum(_TRIGGERS),
        "consideration": _enum(["unit_price", "limit", "volume_incentive", "discount", "return", "other"]),
        "right": _enum(["consignment", "repurchase", "lease", "deposit", "warranty", "multiple_obligations",
                        "capital_improvement", "other"]),
        "amount": _I, "rate": _N, "base": _enum(["total", "excess"]),
        "period_from": _S, "period_to": _S,
        "quote": {"type": "string"}, "page": _I,
    })},
    "events": {"type": "array", "items": _obj({
        "event": {"type": "string", "enum": _TRIGGERS},
        "date": {"type": "string"}, "amount": _I, "quantity": _I, "description": _S,
        "period_from": _S, "period_to": _S, "progress_rate": _N,
        "quote": {"type": "string"}, "page": _I,
    })},
})


# ── 원문 대조 ─────────────────────────────────────────────────────────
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


def date_line(pages: dict[int, str], day: date) -> tuple[int, str] | None:
    """그 날짜가 적힌 첫 원문 줄 → (페이지, 줄)."""
    for p, text in pages.items():
        for line in text.splitlines():
            if has_date(line, day):
                return p, line.strip()[:160]
    return None


def has_value(text: str, value: int) -> bool:
    """금액·수량이 원문에 있는가. 천 단위 쉼표만 없애고 비교한다 (표의 다른 칸 숫자와 이어 붙이지 않는다)."""
    body = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFC", text))
    return re.search(rf"(?<![\d.]){abs(value)}(?![\d])", body) is not None


def has_month(text: str, value: date, near: str | None = None) -> bool:
    """기간 끝점은 월 단위로만 적히는 일이 많다 ("YYYY년 M월~M월", 표의 "M월" 행).

    정확한 날짜, 그 해 바로 뒤(12자 안)에 그 월이 적힌 경우, 또는 인용(near, 표의 한 행)에 그 월이 있고
    같은 문서에 그 해가 적힌 경우에 인정한다.
    """
    if has_date(text, value):
        return True
    body = _compact(text)
    y, m = value.year, value.month
    if any(f in body for f in (f"{y}-{m:02d}", f"{y}.{m:02d}", f"{y}.{m}", f"{y}/{m}")):
        return True
    if re.search(rf"{y}년.{{0,12}}?(?<!\d){m}월", body):
        return True
    row = _compact(near or "")
    return bool(re.search(rf"(?<!\d){m}월", row)) and str(y) in body


def has_rate(text: str, rate: float) -> bool:
    """율이 원문에 있는가 (3%, 3.0%, 0.03 등)."""
    pct = f"{rate * 100:.4f}".rstrip("0").rstrip(".")
    body = _compact(text)
    return f"{pct}%" in body or f"{pct}퍼센트" in body or f"{rate:g}" in body


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def verify_reading(raw: dict[str, Any], pages: dict[int, str], file_name: str) -> DocumentReading:
    """에이전트 출력에서 원문에 없는 인용·값을 버린다. 인용이 없는 항목은 통째로 버린다."""
    text = "\n".join(pages.values())
    warnings: list[str] = []

    def quote_of(item: dict[str, Any], label: str, day: date | None = None) -> Quote | None:
        quote = (item.get("quote") or "").strip()
        page = find_quote(quote, pages, item.get("page"))
        if page is not None:
            return Quote(file_name=file_name, page=page, text=quote)
        found = quote_fragments(quote, pages, item.get("page"))  # 표의 여러 칸을 이어 적은 인용
        if found:
            return Quote(file_name=file_name, page=found[0], text=" … ".join(found[1]))
        line = date_line(pages, day) if day else None  # 사건은 날짜가 적힌 원문 줄을 인용으로 쓴다
        if line:
            return Quote(file_name=file_name, page=line[0], text=line[1])
        warnings.append(f"{label}: 인용이 원문에 없음 → 제외 ({quote[:30]})")
        return None

    def keep(value: Any, ok: bool, label: str) -> Any:
        if value is not None and not ok:
            warnings.append(f"{label} {value} 원문에 없음")
            return None
        return value

    terms: list[ContractTerm] = []
    for i, t in enumerate(raw.get("terms") or [], start=1):
        quote = quote_of(t, f"조건 {i}")
        if quote is None:
            continue
        amount, rate = t.get("amount"), t.get("rate")
        p_from, p_to = _date(t.get("period_from")), _date(t.get("period_to"))
        terms.append(ContractTerm(
            term_id=f"{file_name}#{len(terms) + 1}", category=t["category"], summary=t.get("summary") or quote.text,
            trigger=t.get("trigger") if t["category"] == "recognition" else None,
            consideration=t.get("consideration") if t["category"] == "consideration" else None,
            right=t.get("right") if t["category"] == "right_obligation" else None,
            amount=keep(amount, amount is not None and has_value(text, amount), f"조건 {i} 금액"),
            rate=keep(rate, rate is not None and has_rate(text, rate), f"조건 {i} 율"),
            base=t.get("base"),
            period_from=keep(p_from, p_from is not None and has_date(text, p_from), f"조건 {i} 시작일"),
            period_to=keep(p_to, p_to is not None and has_date(text, p_to), f"조건 {i} 종료일"),
            quote=quote,
        ))

    events: list[EvidenceEvent] = []
    for i, e in enumerate(raw.get("events") or [], start=1):
        day = _date(e.get("date"))
        p_from, p_to = _date(e.get("period_from")), _date(e.get("period_to"))
        near = e.get("quote") or ""
        p_from = keep(p_from, p_from is not None and has_month(text, p_from, near), f"사건 {i} 기간 시작")
        p_to = keep(p_to, p_to is not None and has_month(text, p_to, near), f"사건 {i} 기간 끝")
        if p_to and (day is None or not has_date(text, day)):
            day = p_to  # 날짜 없이 기간으로 확인된 사건(월별·연간 확인 등)은 기간 끝을 사건일로 본다
        on_period = day is not None and day in (p_from, p_to)  # 기간 사건의 날짜는 기간 끝점이라 월 단위로 확인
        if day is None or not (has_date(text, day) or on_period):
            warnings.append(f"사건 {i} 날짜 {e.get('date')} 원문에 없음 → 제외")
            continue
        quote = quote_of(e, f"사건 {i}", day)
        if quote is None:
            continue
        amount, quantity, progress = e.get("amount"), e.get("quantity"), e.get("progress_rate")
        events.append(EvidenceEvent(
            event=e["event"], date=day, quote=quote, description=e.get("description"),
            amount=keep(amount, amount is not None and has_value(text, amount), f"사건 {i} 금액"),
            quantity=keep(quantity, quantity is not None and has_value(text, quantity), f"사건 {i} 수량"),
            period_from=p_from, period_to=p_to,
            progress_rate=keep(progress, progress is not None and has_rate(text, progress), f"사건 {i} 진행률"),
        ))
    return DocumentReading(file_name=file_name, terms=terms, events=events, warnings=warnings)


# ── 에이전트 호출 + 캐시 ──────────────────────────────────────────────
def _cache_key(pdf: Path, cfg: dict[str, Any]) -> str:
    s = load_llm_settings()
    parts = [hashlib.sha256(pdf.read_bytes()).hexdigest(), s.model, s.effort, str(cfg["prompts"]["version"]),
             hashlib.sha256(cfg["prompts"]["read"].encode()).hexdigest()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def page_chunks(pages: dict[int, str], limit: int) -> list[list[int]]:
    """쪽을 순서대로 묶되 묶음 글자 수가 limit을 넘지 않게 한다 (한 쪽이 limit보다 길면 그 쪽만)."""
    chunks: list[list[int]] = []
    size = 0
    for n, text in pages.items():
        if chunks and size + len(text) <= limit:
            chunks[-1].append(n)
            size += len(text)
        else:
            chunks.append([n])
            size = len(text)
    return chunks or [[1]]


def read_document(pdf: Path, cfg: dict[str, Any], ask: Ask = ask_json,
                  cache_dir: Path | None = CACHE_DIR) -> tuple[DocumentReading, dict[int, str], float]:
    """문서 1건 → (읽은 결과, {페이지: 원문}, 비용). 같은 문서·설정이면 캐시를 쓴다."""
    record = read_pdf(pdf)
    pages = {p.page: p.text for p in record.pages}
    name = record.file_name
    if record.read_error or not any(t.strip() for t in pages.values()):
        return DocumentReading(file_name=name, agent_error=record.read_error or "텍스트 없음"), pages, 0.0
    path = cache_dir / f"{_cache_key(pdf, cfg)}.json" if cache_dir else None
    if path and path.is_file():
        return _with_review(json.loads(path.read_text(encoding="utf-8")), pdf, pages, name, cfg, ask, cache_dir, 0.0)
    chunks = page_chunks(pages, cfg["chunk_chars"])

    def ask_chunk(chunk: list[int]) -> tuple[dict[str, Any], float]:
        body = "\n\n".join(f"[page {n}]\n{pages[n]}" for n in chunk)[: cfg["max_document_chars"]]
        part = f" (전체 {len(pages)}쪽 중 {chunk[0]}~{chunk[-1]}쪽)" if len(chunks) > 1 else ""
        # 문서 역할은 본문으로 판단한다 (미리 읽어 둘 수 있게)
        return ask(cfg["prompts"]["read"], f"파일명: {name}{part}\n\n[문서 본문]\n{body}", READ_SCHEMA,
                   "document_reading")

    try:  # 긴 문서는 쪽 묶음으로 나눠 동시에 읽는다 (출력이 길어 느린 문서가 전체 시간을 잡지 않게)
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            parts = list(pool.map(ask_chunk, chunks))
    except Exception as exc:  # noqa: BLE001 — 실패한 문서는 사람 검토로 (캐시에 남기지 않는다)
        return DocumentReading(file_name=name, agent_error=f"문서 읽기 실패 ({type(exc).__name__})"), pages, 0.0
    raw = {"terms": [t for r, _ in parts for t in r.get("terms") or []],
           "events": [e for r, _ in parts for e in r.get("events") or []]}
    usd = sum(u for _, u in parts)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return _with_review(raw, pdf, pages, name, cfg, ask, cache_dir, usd)


def _review_key(pdf: Path, cfg: dict[str, Any]) -> str:
    extra = hashlib.sha256(cfg["prompts"]["review"].encode()).hexdigest()
    return hashlib.sha256(f"{_cache_key(pdf, cfg)}|review|{extra}".encode()).hexdigest()[:24]


def _same_term(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return a.get("category") == b.get("category") and _compact(a.get("quote") or "") == _compact(b.get("quote") or "")


def _with_review(raw: dict[str, Any], pdf: Path, pages: dict[int, str], name: str, cfg: dict[str, Any], ask: Ask,
                 cache_dir: Path | None, usd: float) -> tuple[DocumentReading, dict[int, str], float]:
    """조건 보강 읽기: 조건이 있는 문서(계약서·약정서·정책)만 한 번 더 읽어 빠진 조건을 채운다.

    같은 질문을 다시 하지 않고, 이미 옮긴 조건을 보여 주며 빠진 것만 묻는다. 더한 조건도 원문 대조를 거친다.
    """
    if not cfg.get("term_review") or not raw["terms"]:
        return verify_reading(raw, pages, name), pages, usd
    path = cache_dir / f"{_review_key(pdf, cfg)}.json" if cache_dir else None
    if path and path.is_file():
        extra = json.loads(path.read_text(encoding="utf-8"))
    else:
        body = "\n\n".join(f"[page {n}]\n{t}" for n, t in pages.items())[: cfg["max_document_chars"]]
        known = [{k: t.get(k) for k in ("category", "trigger", "consideration", "right", "summary")}
                 for t in raw["terms"]]
        prompt = (f"파일명: {name}\n\n[이미 옮긴 조건]\n{json.dumps(known, ensure_ascii=False)}\n\n"
                  f"[문서 본문]\n{body}")
        try:
            got, cost = ask(cfg["prompts"]["review"] + "\n" + cfg["prompts"]["read"], prompt, READ_SCHEMA,
                            "term_review")
        except Exception:  # noqa: BLE001 — 보강에 실패하면 첫 읽기 결과만 쓴다
            return verify_reading(raw, pages, name), pages, usd
        usd += cost
        extra = [t for t in got.get("terms") or [] if not any(_same_term(t, k) for k in raw["terms"])]
        if path:
            path.write_text(json.dumps(extra, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_reading({**raw, "terms": raw["terms"] + extra}, pages, name), pages, usd


def read_documents(data_dir: Path, names: Iterable[str] | None = None, ask: Ask = ask_json,
                   cache_dir: Path | None = CACHE_DIR,
                   ) -> tuple[dict[str, DocumentReading], dict[str, dict[int, str]], float]:
    """폴더의 문서를 동시에 읽는다 (names를 주면 그 문서만). 일시 실패한 문서만 다시 시도한다."""
    cfg = load_yaml("contract_review.yaml")
    pdfs = {unicodedata.normalize("NFC", p.name): p for p in data_dir.glob("*.pdf")}
    targets = [pdfs[n] for n in sorted(pdfs if names is None else set(names)) if n in pdfs]
    results: dict[str, tuple[DocumentReading, dict[int, str], float]] = {}

    def one(pdf: Path) -> tuple[DocumentReading, dict[int, str], float]:
        return read_document(pdf, cfg, ask, cache_dir)

    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        for r in pool.map(one, targets):
            results[r[0].file_name] = r
        for _ in range(cfg["read_retries"]):
            failed = [pdfs[n] for n, (r, _, _) in results.items() if (r.agent_error or "").startswith("문서 읽기 실패")]
            if not failed:
                break
            time.sleep(cfg["read_retry_wait_seconds"])
            for r in pool.map(one, failed):
                results[r[0].file_name] = (r[0], r[1], results[r[0].file_name][2] + r[2])
    readings = {n: r for n, (r, _, _) in results.items()}
    pages = {n: p for n, (_, p, _) in results.items()}
    return readings, pages, sum(u for _, _, u in results.values())
