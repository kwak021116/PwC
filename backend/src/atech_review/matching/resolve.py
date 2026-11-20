"""애매한 연결: 에이전트가 좁혀진 후보에서 고르고, Code가 금액 합·기간·후보 범위를 검증한다."""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from llm_runtime import ask_json

from ..matching_schema import DocumentFacts
from ..schema import Transaction
from .documents import Ask
from .link import Ambiguous, Link

RESOLVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"txn_ids": {"type": "array", "items": {"type": "string"}}, "reason": {"type": "string"}},
    "required": ["txn_ids", "reason"],
}


def check_choice(item: Ambiguous, chosen: list[str], by_id: dict[str, Transaction], window: int = 14) -> str | None:
    """에이전트 선택이 맞는지 Code로 확인한다: 후보 안, 금액 합, 기간 안, 날짜(거래일부터 window일 안). 문제가 없으면 None."""
    if not chosen:
        return None  # 해당 없음도 정당한 답이다
    outside = [i for i in chosen if i not in item.candidates]
    if outside:
        return f"후보에 없는 전표 {outside}"
    if len(set(chosen)) != len(chosen):
        return "같은 전표를 두 번 골랐음"
    line = item.line
    if line is None:
        return None
    picked = [by_id[i] for i in chosen]
    if line.amount and sum(t.amount for t in picked) != line.amount:  # 금액 0·없음은 합계를 따지지 않는다
        return f"고른 거래 합계 {sum(t.amount for t in picked):,} ≠ 문서 금액 {line.amount:,}"
    if line.is_period and any(not (line.period_from <= t.date <= line.period_to) for t in picked):  # type: ignore[operator]
        return "기간 밖의 거래를 골랐음"
    if line.date and not line.is_period:
        far = [t.txn_id for t in picked
               if line.date not in (t.date, t.ship_date) and not 0 <= (line.date - t.date).days <= window]
        if far:
            return f"문서 날짜 {line.date}와 맞지 않는 거래 {far} (거래일부터 {window}일 안이어야 함)"
    return None


def _candidate_rows(item: Ambiguous, by_id: dict[str, Transaction], limit: int) -> list[dict[str, Any]]:
    ref = item.line.date or item.line.period_to if item.line else None
    cands = [by_id[i] for i in item.candidates]
    if len(cands) > limit:
        cands = sorted(cands, key=lambda t: abs((t.date - ref).days) if ref else 0)[:limit]
    return [{"txn_id": t.txn_id, "date": t.date.isoformat(), "counterparty": t.counterparty_name,
             "amount": t.amount, "item_or_account": t.item_name or t.account_name, "quantity": t.quantity,
             "memo": t.memo} for t in sorted(cands, key=lambda t: t.date)]


def _batch_prompt(batch: list[tuple[int, Ambiguous, str | None]], doc: DocumentFacts, excerpt: str,
                  by_id: dict[str, Transaction], limit: int) -> str:
    """같은 문서의 애매한 건 여러 개를 한 번에 묻는다. 문서 발췌와 후보 거래표는 한 번만 보낸다."""
    rows: dict[str, dict[str, Any]] = {}
    items = []
    for item_id, item, feedback in batch:
        cand = _candidate_rows(item, by_id, limit)
        rows.update((r["txn_id"], r) for r in cand)
        entry: dict[str, Any] = {
            "item_id": item_id,
            "target": item.line.model_dump(mode="json", exclude_none=True) if item.line else "(문서 전체)",
            "why_code_failed": item.reason,
            "candidate_txn_ids": [r["txn_id"] for r in cand],
        }
        if feedback:
            entry["previous_answer_failed"] = f"{feedback}. 다시 골라라."
        items.append(entry)
    return "\n\n".join([
        f"문서: {doc.file_name} (종류 {doc.kind}, 거래처 {', '.join(doc.counterparties) or '-'})",
        f"판단할 항목 (항목마다 candidate_txn_ids 안에서만 고른다):\n{json.dumps(items, ensure_ascii=False)}",
        f"후보 거래표:\n{json.dumps(sorted(rows.values(), key=lambda r: r['date']), ensure_ascii=False)}",
        f"[문서 발췌]\n{excerpt}",
    ])


BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"item_id": {"type": "integer"}, **RESOLVE_SCHEMA["properties"]},
        "required": ["item_id", "txn_ids", "reason"],
    }}},
    "required": ["answers"],
}


def resolve_ambiguous(
    items: list[Ambiguous], facts: dict[str, DocumentFacts], texts: dict[str, str], txns: list[Transaction],
    cfg: dict[str, Any], ask: Ask = ask_json,
) -> tuple[list[Link], list[dict[str, Any]], float]:
    """맵리듀스로 판단한다. → (채택한 연결, 끝내 못 정한 항목, 비용)

    맵: 같은 문서의 항목을 최대 resolve_batch_size개씩 묶어 resolve_workers개 동시에 호출한다.
    리듀스: 항목마다 Code가 따로 검증해 통과한 것만 채택한다.
    재시도: 실패·누락 항목만 사유를 붙여 한 건씩(역시 동시에) 다시 묻는다 (resolve_retries번).
    """
    by_id = {t.txn_id: t for t in txns}
    size, workers, limit = cfg["resolve_batch_size"], cfg["resolve_workers"], cfg["max_candidates"]
    window = cfg.get("date_window_days", 14)
    links: list[Link] = []
    total = 0.0
    # 검증할 단서가 없는 항목은 고르게 하지 않는다 (아무거나 골라도 통과하므로) → 미해결로 보고
    skipped = [item for item in items if not item.checkable]
    pending: dict[int, tuple[Ambiguous, str | None]] = {i: (item, None) for i, item in enumerate(items) if item.checkable}

    for round_no in range(1 + cfg["resolve_retries"]):
        if not pending:
            break
        by_doc: dict[str, list[tuple[int, Ambiguous, str | None]]] = defaultdict(list)
        for i, (item, feedback) in pending.items():
            by_doc[item.file_name].append((i, item, feedback))
        step = size if round_no == 0 else 1  # 재시도는 한 건씩 (다른 항목의 오류에 휩쓸리지 않게)
        batches = [(f, group[k:k + step]) for f, group in by_doc.items() for k in range(0, len(group), step)]

        def call(job: tuple[str, list[tuple[int, Ambiguous, str | None]]]) -> tuple[list, dict | None, float, str]:
            file_name, batch = job
            prompt = _batch_prompt(batch, facts[file_name], texts.get(file_name, "")[:2000], by_id, limit)
            try:
                answer, usd = ask(cfg["prompts"]["resolve"], prompt, BATCH_SCHEMA, "resolve_links")
                return batch, answer, usd, ""
            except Exception as exc:  # noqa: BLE001 — 호출 실패는 그 묶음만 재시도·사람 검토로
                return batch, None, 0.0, f"LLM 호출 실패 ({type(exc).__name__})"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(call, batches))

        next_pending: dict[int, tuple[Ambiguous, str | None]] = {}
        for batch, answer, usd, error in results:
            total += usd
            answers = {a.get("item_id"): a for a in (answer or {}).get("answers", [])}
            for i, item, _ in batch:
                got = answers.get(i)
                if got is None:
                    next_pending[i] = (item, error or "이 항목의 답이 없음")
                    continue
                chosen = [str(t) for t in got.get("txn_ids") or []]
                problem = check_choice(item, chosen, by_id, window)
                if problem:
                    next_pending[i] = (item, problem)
                    continue
                reason = (got.get("reason") or "에이전트 판단").strip()
                detail = f"에이전트: {reason} (Code 검증 통과)"
                links += [Link(t, item.file_name, None, "llm", detail) for t in chosen]
        pending = next_pending

    unresolved = [
        {"file_name": item.file_name, "line": item.line.model_dump(mode="json") if item.line else None,
         "reason": f"{item.reason}; 에이전트 답 검증 실패: {feedback}"}
        for item, feedback in pending.values()
    ] + [
        {"file_name": item.file_name, "line": item.line.model_dump(mode="json") if item.line else None,
         "reason": f"{item.reason}; 고른 답을 검증할 단서(금액과 날짜·기간)가 없어 고르지 않음"}
        for item in skipped
    ]
    return links, unresolved, total
