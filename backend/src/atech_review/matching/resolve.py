"""코드가 못 정한 연결: 에이전트가 검색 조건을 만들고, Code가 원장에서 그대로 실행·검증한다.

Code는 추측으로 후보를 줄이거나 잘라 주지 않는다. 무엇으로 찾을지는 문서를 읽은 에이전트가 정하고, 그 조건은 기록으로 남는다.
결과가 많으면 목록 대신 건수·분포·합계만 돌려주어 문서 값으로 조건을 더하게 한다.
고른 답은 Code가 문서 값(금액 합·기간·날짜)으로 검증하고, 검증 단서가 없는 답은 연결하지 않고 제안으로만 남긴다.
"""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from llm_runtime import ask_json

from ..document_reader import normalize_match_text
from ..matching_schema import DocumentFacts, DocumentLine
from ..schema import Transaction
from .documents import Ask
from .link import Ambiguous, Link

_NS, _NI = {"type": ["string", "null"]}, {"type": ["integer", "null"]}
QUERY_FIELDS = ["ledger", "counterparty", "contract_no", "date_from", "date_to", "amount_min", "amount_max",
                "quantity", "item_contains", "account_contains", "memo_contains"]
QUERY_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {"ledger": {"type": ["string", "null"], "enum": ["AR", "AP", None]},
                   "counterparty": _NS, "contract_no": _NS, "date_from": _NS, "date_to": _NS,
                   "amount_min": _NI, "amount_max": _NI, "quantity": _NI,
                   "item_contains": _NS, "account_contains": _NS, "memo_contains": _NS},
    "required": QUERY_FIELDS,
}
STEP_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {"action": {"type": "string", "enum": ["search", "answer", "none", "cannot_narrow"]},
                   "query": {"anyOf": [QUERY_SCHEMA, {"type": "null"}]},
                   "txn_ids": {"type": "array", "items": {"type": "string"}},
                   "reason": {"type": "string"}},
    "required": ["action", "query", "txn_ids", "reason"],
}
ACTION_LABELS = {"none": "원장에 해당 거래 없음 (미계상 의심)", "cannot_narrow": "문서 정보로 거래를 가를 수 없음"}


# ── 검색 도구 (Code) ─────────────────────────────────────────────────
def search_ledger(query: dict[str, Any], txns: list[Transaction]) -> list[Transaction]:
    """조건을 그대로 실행한다. 거래처는 정리한 이름이 같은지, 글자 조건은 포함 여부, 나머지는 같음·범위."""
    q = {k: v for k, v in query.items() if v is not None and v != ""}
    out = []
    for t in txns:
        d = t.date.isoformat()
        if (q.get("ledger") and t.ledger != q["ledger"]
                or q.get("counterparty") and normalize_match_text(q["counterparty"]) != normalize_match_text(t.counterparty_name)
                or q.get("contract_no") and (t.contract_no or "") != q["contract_no"]
                or q.get("date_from") and d < q["date_from"] or q.get("date_to") and d > q["date_to"]
                or "amount_min" in q and abs(t.amount) < q["amount_min"] or "amount_max" in q and abs(t.amount) > q["amount_max"]
                or "quantity" in q and t.quantity != q["quantity"]):
            continue
        texts = {"item_contains": t.item_name, "account_contains": t.account_name, "memo_contains": t.memo}
        if all(normalize_match_text(q[k]) in normalize_match_text(v or "") for k, v in texts.items() if q.get(k)):
            out.append(t)
    return out


def _row(t: Transaction) -> dict[str, Any]:
    row = {"txn_id": t.txn_id, "ledger": t.ledger, "date": t.date.isoformat(), "counterparty": t.counterparty_name,
           "amount": t.amount, "contract_no": t.contract_no, "item": t.item_name, "account": t.account_name,
           "quantity": t.quantity, "ship_date": t.ship_date.isoformat() if t.ship_date else None, "memo": t.memo}
    return {k: v for k, v in row.items() if v is not None}


def search_result(hits: list[Transaction], show_rows: int) -> dict[str, Any]:
    """적으면 목록과 합계, 많으면 건수·분포·합계만 (잘라서 일부만 보여 주지 않는다)."""
    base = {"count": len(hits), "sum": sum(t.amount for t in hits)}
    if len(hits) <= show_rows:
        return {**base, "rows": [_row(t) for t in hits]}
    return {**base, "too_many": f"{show_rows}건을 넘어 목록 대신 분포만 보여 줌. 문서에 적힌 값으로 조건을 더하라.",
            "by_counterparty": dict(Counter(t.counterparty_name for t in hits).most_common(10)),
            "by_month": dict(sorted(Counter(t.date.strftime("%Y-%m") for t in hits).items())),
            "amount_range": [min(t.amount for t in hits), max(t.amount for t in hits)],
            "frequent_amounts": dict(Counter(t.amount for t in hits).most_common(5))}


# ── 검증 (Code) ──────────────────────────────────────────────────────
def check_choice(item: Ambiguous, chosen: list[str], seen: set[str], by_id: dict[str, Transaction],
                 window: int = 14) -> str | None:
    """에이전트 선택이 맞는지 Code로 확인한다: 검색 결과로 본 거래 안, 금액 합, 기간 안, 날짜. 문제가 없으면 None."""
    if not chosen:
        return None
    outside = [i for i in chosen if i not in seen]
    if outside:
        return f"검색 결과로 보지 않은 전표 {outside}"
    if len(set(chosen)) != len(chosen):
        return "같은 전표를 두 번 골랐음"
    line = item.line
    if line is None:
        return None
    if line.scope_error:
        return f"행의 원문·적용 범위 검증 실패: {line.scope_error}"
    picked = [by_id[i] for i in chosen]
    if line.amount is not None and abs(sum(t.amount for t in picked)) != abs(line.amount):
        return f"고른 거래 합계 {sum(t.amount for t in picked):,} ≠ 문서 금액 {line.amount:,}"
    if line.is_period and any(not (line.period_from <= t.date <= line.period_to) for t in picked):  # type: ignore[operator]
        return "기간 밖의 거래를 골랐음"
    if line.date and not line.is_period:
        far = [t.txn_id for t in picked
               if line.date not in (t.date, t.ship_date) and not 0 <= (line.date - t.date).days <= window]
        if far:
            return f"문서 날짜 {line.date}와 맞지 않는 거래 {far} (거래일부터 {window}일 안이어야 함)"
    return None


def verifiable(line: DocumentLine | None, chosen: list[Transaction], txns: list[Transaction]) -> bool:
    """고른 답을 검증할 단서가 있는가. 금액이 있고, 날짜·기간이 있거나 그 거래처에 같은 금액 거래가 하나뿐이어야 한다.
    (금액만 있고 같은 금액이 여럿이면 아무거나 골라도 합계 검증을 통과하므로 검증이 아니다.)"""
    if line is None or line.amount is None or line.kind != "transaction" or line.scope_error:
        return False
    if line.is_period or line.date:
        return True
    parties = {t.counterparty_name for t in chosen}
    return sum(t.counterparty_name in parties and abs(t.amount) == abs(line.amount) for t in txns) == 1


# ── 에이전트 검색 루프 ───────────────────────────────────────────────
def _head(item: Ambiguous, doc: DocumentFacts, text: str, already: list[str], parties: dict[str, list[str]]) -> str:
    target = item.line.model_dump(mode="json", exclude_none=True) if item.line else "(문서 전체: 이 문서가 다루는 거래)"
    return "\n".join([
        f"문서: {doc.file_name} (종류 {doc.kind}, 거래처 {', '.join(doc.counterparties) or '-'}, "
        f"계약번호 {', '.join(doc.contract_nos) or '-'})",
        f"찾을 대상: {json.dumps(target, ensure_ascii=False)}",
        f"코드가 이 문서에 이미 연결한 전표: {already or '없음'}",
        f"원장 거래처 목록 (AR 매출, AP 비용): {json.dumps(parties, ensure_ascii=False)}",
        f"[문서 원문]\n{text}",
    ])


def _search_item(item: Ambiguous, head: str, txns: list[Transaction], cfg: dict[str, Any], ask: Ask) -> dict[str, Any]:
    """한 항목을 검색 루프로 판단한다. → {action, txn_ids, reason, seen, searches, usd, error}"""
    limit, show = cfg["search_max"], cfg["search_show_rows"]
    history: list[str] = []
    seen: set[str] = set()
    usd, searches = 0.0, 0
    for _ in range(limit + 2):  # 검색 limit번 + 답 1번 (+ 상한을 넘긴 검색 요청 1번)
        prompt = head + ("\n\n[지금까지의 검색]\n" + "\n".join(history) if history else "")
        if searches >= limit:
            prompt += "\n\n검색 횟수를 다 썼다. answer/none/cannot_narrow 중 하나로 답하라."
        try:
            step, cost = ask(cfg["prompts"]["search"], prompt, STEP_SCHEMA, "search_or_answer")
        except Exception as exc:  # noqa: BLE001 — 호출 실패는 그 항목만 사람 검토로
            return {"action": "error", "reason": f"LLM 호출 실패 ({type(exc).__name__})", "txn_ids": [],
                    "seen": seen, "searches": history, "usd": usd}
        usd += cost
        if step.get("action") == "search":
            if searches >= limit or not step.get("query"):
                history.append("검색 횟수를 넘긴 요청은 실행하지 않음")
                searches = limit
                continue
            searches += 1
            query = {k: v for k, v in step["query"].items() if v is not None}
            hits = search_ledger(query, txns)
            result = search_result(hits, show)
            if "rows" in result:
                seen.update(t.txn_id for t in hits)
            history.append(f"{searches}. 조건 {json.dumps(query, ensure_ascii=False)} → {json.dumps(result, ensure_ascii=False)}")
            continue
        return {"action": step.get("action"), "reason": (step.get("reason") or "").strip(),
                "txn_ids": [str(t) for t in step.get("txn_ids") or []], "seen": seen, "searches": history, "usd": usd}
    return {"action": "error", "reason": "답 없이 검색만 반복", "txn_ids": [], "seen": seen, "searches": history,
            "usd": usd}


def resolve_by_search(
    items: list[Ambiguous], facts: dict[str, DocumentFacts], texts: dict[str, str], txns: list[Transaction],
    cfg: dict[str, Any], ask: Ask = ask_json, already: dict[str, list[str]] | None = None,
) -> tuple[list[Link], list[dict[str, Any]], float]:
    """항목마다 검색 루프를 돌린다 (항목끼리는 동시에). → (채택한 연결, 사람 검토 항목, 비용)"""
    by_id = {t.txn_id: t for t in txns}
    window = cfg.get("date_window_days", 14)
    parties = {lg: sorted({t.counterparty_name for t in txns if t.ledger == lg}) for lg in ("AR", "AP")}
    already = already or {}

    def run(item: Ambiguous) -> dict[str, Any]:
        head = _head(item, facts[item.file_name], texts.get(item.file_name, "")[:cfg["max_document_chars"]],
                     already.get(item.file_name, []), parties)
        return _search_item(item, head, txns, cfg, ask)

    with ThreadPoolExecutor(max_workers=cfg["resolve_workers"]) as pool:
        results = list(pool.map(run, items))

    links: list[Link] = []
    review: list[dict[str, Any]] = []
    for item, r in zip(items, results):
        chosen = r["txn_ids"]
        suggested: list[str] = []
        if r["action"] == "answer" and chosen:
            problem = check_choice(item, chosen, r["seen"], by_id, window)
            if problem is None and verifiable(item.line, [by_id[i] for i in chosen], txns):
                links += [Link(t, item.file_name, None, "llm", f"에이전트 검색: {r['reason']} (Code 검증 통과)")
                          for t in chosen]
                continue
            why = f"고른 답 검증 실패: {problem}" if problem else "고른 답을 검증할 단서가 없어 연결하지 않고 제안으로 남김"
            suggested = chosen if problem is None else []
        elif r["action"] == "answer":
            why = "에이전트가 거래를 고르지 않음"
        else:
            why = ACTION_LABELS.get(r["action"], r["reason"])
        review.append({"file_name": item.file_name, "line": item.line.model_dump(mode="json") if item.line else None,
                       "reason": f"{item.reason}; {why}", "agent_reason": r["reason"],
                       "suggested_txn_ids": suggested, "searches": r["searches"]})
    return links, review, sum(r["usd"] for r in results)
