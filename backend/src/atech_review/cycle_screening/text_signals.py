"""text_signals 노드 (LLM + Code 검증) — 수치로 안 잡히는 위험 표현을 찾는다.

전표마다 묻지 않고 고유 문구 단위로 한 번만 해석한 뒤 전표에 펼친다. LLM이 찾은 신호는 문구 원문을
그대로 인용해야 하며, Code가 문자열 일치로 확인한다. 이 신호는 우선순위 상향(raise)에만 쓰고 제외에는 쓰지 않는다.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from ..schema import NormalizedData, Transaction
from .models import LLMCall, Signal

FINANCIAL_ASSERTIONS = (
    "revenue_collection.cutoff", "revenue_collection.occurrence", "revenue_collection.terms",
    "acquisition_payment.occurrence", "acquisition_payment.classification", "acquisition_payment.cutoff",
    "acquisition_payment.completeness",
)


class TextHit(BaseModel):
    text_id: str = Field(description="문구 목록의 ID 그대로 (예: M1, E3)")
    code: Literal["RX-4", "PC-2", "PC-3", "PP-2"]
    quote: str = Field(description="문구 원문의 일부를 그대로")


class FinancialHit(BaseModel):
    assertion: str = Field(description="관련 주장 (지정된 목록 중 하나)")
    quote: str = Field(description="재무요약 메모 원문의 일부를 그대로")


class TextSignalDraft(BaseModel):
    hits: list[TextHit] = Field(default_factory=list)
    financial: list[FinancialHit] = Field(default_factory=list)


class LLM(Protocol):
    def parse(self, node: str, system: str, user: str, schema: type[BaseModel], effort: str,
              max_output_tokens: int) -> tuple[BaseModel | None, LLMCall]: ...


def _squash(text: str) -> str:
    return " ".join(text.split())


def build_texts(data: NormalizedData) -> tuple[dict[str, str], dict[str, list[Transaction]]]:
    """고유 문구 목록. M* = 매출 적요, E* = 비용 (계정, 적요) 쌍, F = 재무요약 메모."""
    texts: dict[str, str] = {}
    owners: dict[str, list[Transaction]] = {}
    memo_txns: dict[str, list[Transaction]] = defaultdict(list)
    for t in data.sales:
        if t.memo:
            memo_txns[t.memo].append(t)
    for i, (memo, txns) in enumerate(sorted(memo_txns.items()), 1):
        texts[f"M{i}"], owners[f"M{i}"] = f"매출 적요: {memo}", txns
    pair_txns: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
    for t in data.expenses:
        if t.memo or t.account_name:
            pair_txns[(t.account_name or "-", t.memo or "-")].append(t)
    for i, ((account, memo), txns) in enumerate(sorted(pair_txns.items()), 1):
        texts[f"E{i}"], owners[f"E{i}"] = f"비용 계정: {account} | 적요: {memo}", txns
    if data.financials.memo:
        texts["F"] = f"재무요약 메모: {data.financials.memo}"
        owners["F"] = []
    return texts, owners


def verify_hits(draft: TextSignalDraft, texts: dict[str, str]) -> tuple[list[TextHit], list[FinancialHit], list[str]]:
    hits, financial, errors = [], [], []
    for h in draft.hits:
        text = texts.get(h.text_id.strip())
        allowed = (("RX-4",) if h.text_id.startswith("M")
                   else ("PC-2", "PC-3", "PP-2") if h.text_id.startswith("E") else ())
        quote = _squash(h.quote.strip().strip("'\""))
        if text is None or h.code not in allowed:
            errors.append(f"{h.text_id}: {h.code}는 이 문구에 쓸 수 없는 코드입니다")
        elif not quote or quote not in _squash(text.split(":", 1)[1]):
            errors.append(f"{h.text_id}: 인용 '{h.quote}'가 문구 원문에 없습니다")
        else:
            hits.append(h)
    memo = _squash(texts.get("F", ""))
    for f in draft.financial:
        quote = _squash(f.quote.strip().strip("'\""))
        if f.assertion not in FINANCIAL_ASSERTIONS:
            errors.append(f"financial: 알 수 없는 주장 '{f.assertion}'")
        elif not quote or quote not in memo:
            errors.append(f"financial: 인용 '{f.quote}'가 재무요약 메모에 없습니다")
        else:
            financial.append(f)
    return hits, financial, errors


def text_batches(texts: dict[str, str], size: int) -> list[list[str]]:
    """같은 종류(M 매출 적요 / E 비용 쌍)끼리 size개씩 나눈다. 재무요약 메모(F)는 따로 한 배치."""
    batches: list[list[str]] = []
    for prefix in ("M", "E"):
        ids = [tid for tid in texts if tid.startswith(prefix)]
        batches += [ids[i:i + size] for i in range(0, len(ids), size)]
    if "F" in texts:
        batches.append(["F"])
    return batches


def _ask(batch: list[str], texts: dict[str, str], cfg: dict[str, Any], llm: LLM,
         n: int) -> tuple[TextSignalDraft | None, LLMCall]:
    listing = "\n".join(f"[{tid}] {texts[tid]}" for tid in batch)
    user = cfg["prompts"]["text_signals"].replace("{texts}", listing)
    return llm.parse(f"text_signals:{n}", cfg["prompts"]["system"], user, TextSignalDraft, cfg["llm"]["effort"],
                     max_output_tokens=400 + 60 * len(batch))


def text_signals(data: NormalizedData, cfg: dict[str, Any], llm: LLM | None,
                 budget_left: int) -> tuple[list[Signal], list[dict[str, Any]], list[LLMCall]]:
    texts, owners = build_texts(data)
    if not texts:
        return [], [], []
    if llm is None or budget_left <= 0:
        why = "LLM 없음" if llm is None else "토큰 예산 소진"
        return [], [{"type": "text_signals_skipped", "reason": why, "texts": len(texts)}], []
    llm_cfg = cfg["llm"]
    batches = text_batches(texts, llm_cfg.get("text_batch_size", 40))
    with ThreadPoolExecutor(max_workers=llm_cfg.get("max_concurrency", 8)) as pool:
        answers = list(pool.map(lambda nb: _ask(nb[1], texts, cfg, llm, nb[0]), enumerate(batches, 1)))
    calls = [call for _, call in answers]
    drafts = [draft for draft, _ in answers if draft is not None]
    failed = [{"batch": b, "error": call.error}
              for b, (draft, call) in zip(batches, answers, strict=True) if draft is None]
    merged = TextSignalDraft(hits=[h for d in drafts for h in d.hits],
                             financial=[f for d in drafts for f in d.financial])
    hits, financial, errors = verify_hits(merged, texts)
    R = cfg["reasons"]
    signals: list[Signal] = []
    for h in hits:
        r = R[h.code]
        by_party: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
        for t in owners[h.text_id]:
            by_party[(t.ledger, t.counterparty_code)].append(t)
        for (ledger, code), txns in by_party.items():
            signals.append(Signal(code=h.code, cycle=r["cycle"], assertion=r["assertion"], effect=r["effect"],
                                  priority=r.get("priority", "Low"), ledger=ledger, counterparty_code=code,
                                  txn_ids=[t.txn_id for t in txns], source="llm",
                                  fact=f"{r['name']}: '{h.quote}' ({texts[h.text_id]})"))
    diagnostics: list[dict[str, Any]] = [{"type": "elevate", "key": f.assertion, "quote": f.quote, "code": "XC-5"}
                                         for f in financial]
    if errors:
        diagnostics.append({"type": "text_signals_rejected", "errors": errors})
    if failed:  # 실패한 배치의 문구는 신호 없이 넘어간다 (상향 신호라 재현율에는 영향 없음)
        diagnostics.append({"type": "text_signals_failed", "batches": failed})
    diagnostics.append({"type": "text_signals", "texts": len(texts), "batches": len(batches), "hits": len(hits),
                        "financial": len(financial)})
    return signals, diagnostics, calls
