"""③ 쟁점 검토: 모든 검토 단위에 같은 질문을 하고, 적정·오류는 Code가 정한다.

에이전트는 해석이 필요한 사실만 답한다: 처리 방식(성격·분류), 충당·감액 필요(평가), 원장에 없는 이행 금액(완전성),
코드가 정하지 못한 충족일(기간귀속). Code는 그 값이 이 검토 단위의 증빙·조건 안에 있는지 확인하고, 결산일·원장
기록과 비교해 상태를 정한다. 판정에 필요한 값이 없으면 오류가 아니라 자료 부족이다.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from ..contract_review_schema import TREATMENT_LABELS, VALUE_KEYS, ContractTerm, DocumentReading, Finding
from ..matching.documents import Ask
from .checks import ReviewUnit, txn_event_sources
from .reading import has_value

LEDGER_LABELS = {"AR": "매출원장", "AP": "비용원장"}

_ITEM = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "assertion": {"type": "string", "enum": ["classification", "cutoff", "valuation", "completeness"]},
        "status": {"type": "string", "enum": ["ok", "issue", "insufficient"]},
        "txn_ids": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
        "term_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_files": {"type": "array", "items": {"type": "string"}},
        "values": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "value": {"type": "string"}}, "required": ["name", "value"]}},
        "missing_item": {"type": ["string", "null"]},
        # 성격·분류: 에이전트는 처리 방식만 답하고, 적정·오류는 Code가 둘을 비교해 정한다
        "expected_treatment": {"type": ["string", "null"], "enum": [*TREATMENT_LABELS, None]},
        "recorded_treatment": {"type": ["string", "null"], "enum": [*TREATMENT_LABELS, None]},
        "split_required": {"type": ["boolean", "null"]},
        # 수행의무 분리: 의무별 가격이 적힌 조건 (없으면 빈 목록)
        "price_term_ids": {"type": "array", "items": {"type": "string"}},
        # 평가: 충당금·충당부채·감액이 필요한가 (적정·오류는 Code가 이 값으로 정한다)
        "adjustment_required": {"type": ["boolean", "null"]},
    },
    "required": ["assertion", "status", "txn_ids", "summary", "term_ids", "evidence_files", "values", "missing_item",
                 "expected_treatment", "recorded_treatment", "split_required", "price_term_ids",
                 "adjustment_required"],
}
JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {"findings": {"type": "array", "items": _ITEM}}, "required": ["findings"],
}


def term_aliases(terms: list[ContractTerm]) -> dict[str, str]:
    """프롬프트에 보여 줄 짧은 조건 ID (t1, t2 …) → 실제 term_id. 긴 파일명을 옮겨 적다 틀리지 않게 한다."""
    return {f"t{i}": t.term_id for i, t in enumerate(terms, start=1)}


def _term_row(t: ContractTerm, short: dict[str, str]) -> dict[str, Any]:
    alias = {v: k for k, v in short.items()}
    row = {k: v for k, v in t.model_dump(mode="json").items() if v is not None and k not in ("quote", "term_id")}
    return {"term_id": alias.get(t.term_id, t.term_id), **row, "file": t.quote.file_name, "quote": t.quote.text}


def _unit_events(unit: ReviewUnit, readings: dict[str, DocumentReading]) -> list[tuple[str, Any]]:
    """검토 단위 거래들의 사건만 (여러 거래처가 함께 적힌 문서의 다른 행은 빼고), 중복 없이."""
    seen: dict[int, tuple[str, Any]] = {}
    for t in unit.txns:
        for f, e in txn_event_sources(unit, t, readings):
            seen.setdefault(id(e), (f, e))
    return list(seen.values())


def _event_row(f: str, e: Any) -> dict[str, Any]:
    return {k: v for k, v in {"file": f, "event": e.event, "date": e.date.isoformat(), "amount": e.amount,
                              "quantity": e.quantity, "description": e.description,
                              "period_from": e.period_from and e.period_from.isoformat(),
                              "period_to": e.period_to and e.period_to.isoformat(),
                              "progress_rate": e.progress_rate}.items() if v is not None}


UNMATCHED_ROWS = 20  # 프롬프트에 보여 줄 '원장 거래와 맞지 않은 행'의 최대 수


def unmatched_events(unit: ReviewUnit, readings: dict[str, DocumentReading]) -> list[tuple[str, Any]]:
    """이 검토 단위에만 연결된 증빙에서 어느 원장 거래와도 맞지 않은 금액 행 (원장에 없는 이행의 후보).
    여러 검토 단위가 함께 쓰는 문서(여러 거래처 목록 등)는 다른 단위의 행이 섞이므로 보지 않는다."""
    seen = {id(e) for _, e in _unit_events(unit, readings)}
    rows = [(f, e) for f in unit.own_files if f in readings for e in readings[f].events
            if e.amount and id(e) not in seen]
    return rows[:UNMATCHED_ROWS]


def valuation_facts(unit: ReviewUnit, readings: dict[str, DocumentReading]) -> list[tuple[str, Any]]:
    """이행 외의 사실(회수·채무조정·보증 추정·반품 등). 있으면 평가를 에이전트에게 맡긴다."""
    return [(f, e) for f, e in _unit_events(unit, readings) if e.event == "other"]


def judge_prompt(unit: ReviewUnit, targets: list[ContractTerm], terms: list[ContractTerm],
                 readings: dict[str, DocumentReading], code_findings: list[Finding], errors: list[str],
                 references: list[str] | None = None) -> str:
    short = term_aliases(terms)
    txns = [{k: v for k, v in {
                "txn_id": t.txn_id, "ledger": f"{t.ledger} ({LEDGER_LABELS.get(t.ledger, '')})",
                "account": t.account_name, "date": t.date.isoformat(), "amount": t.amount,
                "quantity": t.quantity, "item": t.item_name}.items() if v is not None} | {
             "evidence_files": [d.file_name for d in unit.matches[t.txn_id].documents if d.role == "evidence"]}
            for t in unit.txns]
    events = [_event_row(f, e) for f, e in _unit_events(unit, readings)]
    done = [{"assertion": f.assertion, "status": f.status, "txn_ids": f.txn_ids[:5], "summary": f.summary}
            for f in code_findings if f.status != "ok"]
    parts = [
        f"[검토 단위] {unit.review_id} / 거래처 {', '.join(unit.counterparty_names)}",
        "[성격을 바꿀 수 있는 조건·코드가 정하지 못한 인식 조건]\n"
        + json.dumps([_term_row(t, short) for t in targets], ensure_ascii=False),
        "[모든 조건 (계약서 + 회계정책)]\n" + json.dumps([_term_row(t, short) for t in terms], ensure_ascii=False),
        "[거래]\n" + json.dumps(txns, ensure_ascii=False),
        "[증빙 사건]\n" + json.dumps(events, ensure_ascii=False),
        "[이 검토 단위의 증빙 중 원장 거래와 맞지 않은 행]\n"
        + json.dumps([_event_row(f, e) for f, e in unmatched_events(unit, readings)], ensure_ascii=False),
        "[평가 대상 사실]\n" + json.dumps([{"file": f, "date": e.date.isoformat(), "description": e.description,
                                         "amount": e.amount} for f, e in valuation_facts(unit, readings)],
                                       ensure_ascii=False),
        "[Code가 이미 판정한 문제 (다시 판정하지 마라)]\n" + json.dumps(done, ensure_ascii=False),
    ]
    if references:  # 감사 기준 등 외부 근거 (RAG를 연결하면 여기로 들어온다)
        parts.append("[참고 기준]\n" + "\n".join(references))
    if errors:
        parts.append("[이전 답이 검증에 실패한 이유 — 고쳐서 다시 답하라]\n" + "\n".join(errors))
    return "\n\n".join(parts)


def allowed_assertions(targets: list[ContractTerm]) -> set[str]:
    """에이전트가 답할 수 있는 주장: 성격·분류, 평가, 완전성(원장에 없는 이행)은 항상.
    기간귀속은 코드가 정하지 못한 인식 조건이 넘어왔을 때만."""
    allowed = {"classification", "valuation", "completeness"}
    return allowed | ({"cutoff"} if any(t.category == "recognition" for t in targets) else set())


def _iso(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _month_ends(start: date, end: date) -> set[date]:
    """기간 안의 월말 (월 단위로 이행·정산하는 계약의 충족일 후보)."""
    out, y, m = set(), start.year, start.month
    while (y, m) <= (end.year, end.month):
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        last = date.fromordinal(nxt.toordinal() - 1)
        if start <= last <= end:
            out.add(last)
        y, m = nxt.year, nxt.month
    return out


def known_dates(unit: ReviewUnit, terms: list[ContractTerm], readings: dict[str, DocumentReading]) -> set[date]:
    """에이전트가 충족일로 고를 수 있는 날짜: 증빙 사건일, 증빙·계약 기간의 끝점, 그 기간 안의 월말."""
    events = [e for _, e in _unit_events(unit, readings)]
    periods = [(x.period_from, x.period_to) for x in [*events, *terms] if x.period_from and x.period_to]
    days = {e.date for e in events} | {d for p in periods for d in p}
    return days | {d for a, b in periods for d in _month_ends(a, b)}


def _cutoff_status(item: dict[str, Any], values: dict[str, Any], unit: ReviewUnit, terms: list[ContractTerm],
                   readings: dict[str, DocumentReading],
                   closing: date) -> tuple[list[tuple[list[str], str]], str | None]:
    """기간귀속은 에이전트가 고른 충족일(또는 기간 끝)로 Code가 판정한다. → ([(거래들, 상태)], 문제)."""
    day = _iso(values.get("condition_date")) or _iso(values.get("period_to"))
    if day is None:
        return [], "기간귀속에는 values에 condition_date(조건 충족일) 또는 period_to(기간 끝)가 필요함"
    if day not in known_dates(unit, terms, readings):
        return [], f"충족일 {day}이 이 검토 단위의 증빙 사건일·기간에 없음"
    by_id = {t.txn_id: t for t in unit.txns}
    late = [i for i in item["txn_ids"] if day > closing and by_id[i].date <= closing]
    fine = [i for i in item["txn_ids"] if i not in late]
    return [(ids, status) for ids, status in ((late, "issue"), (fine, "ok")) if ids], None


def date_source(day: date, unit: ReviewUnit, terms: list[ContractTerm],
                readings: dict[str, DocumentReading]) -> str | None:
    """에이전트가 고른 날짜가 나온 곳: 그 날짜의 증빙 사건 파일, 없으면 그 날짜가 기간 끝점인 조건."""
    for f, e in _unit_events(unit, readings):
        if day in (e.date, e.period_from, e.period_to):
            return f
    return next((t.term_id for t in terms if day in (t.period_from, t.period_to)), None)


def performed_before(unit: ReviewUnit, txn_ids: list[str], terms: list[ContractTerm],
                     readings: dict[str, DocumentReading], closing: date) -> bool:
    """이 거래들의 이행이 모두 결산일 전에 끝났는가: 증빙 사건이 있고, 사건일·기간 끝이 모두 결산일 이전이며,
    결산일을 넘는 용역·이용 기간 조건이 없다."""
    by_id = {t.txn_id: t for t in unit.txns}
    events = [e for i in txn_ids if i in by_id for _, e in txn_event_sources(unit, by_id[i], readings)]
    later = [t for t in terms if t.category == "recognition" and t.trigger == "service_period"
             and t.period_to and t.period_to > closing]
    return bool(events) and not later and all((e.period_to or e.date) <= closing for e in events)


def _classification_status(item: dict[str, Any], unit: ReviewUnit, terms: list[ContractTerm],
                           readings: dict[str, DocumentReading],
                           closing: date | None) -> tuple[str, str | None, dict[str, Any], str | None]:
    """성격·분류는 에이전트가 답한 기대 처리와 원장 처리를 Code가 비교해 정한다. → (상태, 문제, values, 필요 자료).

    수행의무 분리는 의무별 인식 시점이 갈릴 때만 영향이 있다. 이행이 모두 결산일 전에 끝났으면 분리해도 결과가 같아
    적정, 아니면 배분에 쓸 의무별 가격이 있어야 오류 의심이고 없으면 자료 부족이다.
    """
    expected, recorded = item.get("expected_treatment"), item.get("recorded_treatment")
    if not expected or not recorded:
        return "ok", "성격·분류에는 expected_treatment와 recorded_treatment가 필요함", {}, None
    ledgers = {t.ledger for t in unit.txns if t.txn_id in item["txn_ids"]}
    if "AR" in ledgers and recorded != "revenue":
        return "ok", "매출원장 거래의 recorded_treatment는 revenue여야 함", {}, None
    # 회사가 받은 대가(매출원장)는 비용이 될 수 없고, 낸 대가(비용원장)는 매출이 될 수 없다
    if "AR" in ledgers and expected == "expense" or "AP" in ledgers and expected in ("revenue", "revenue_deduction"):
        side = "매출" if "AR" in ledgers else "비용"
        return "ok", f"{side}원장 거래의 expected_treatment로 {expected}는 맞지 않음", {}, None
    # 수행의무 분리는 수익 인식 개념이다. 비용 거래의 선급분은 기간귀속이 따로 판정한다
    split = bool(item.get("split_required")) and "AR" in ledgers
    values = {"expected_treatment": expected, "recorded_treatment": recorded, "split_required": split}
    if expected != recorded:
        return "issue", None, values, None
    if not split:
        return "ok", None, values, None
    if closing and performed_before(unit, item["txn_ids"], terms, readings, closing):
        return "ok", None, values, None
    by_term = {t.term_id: t for t in terms}
    prices = [t for t in item.get("price_term_ids") or [] if t in by_term and by_term[t].category == "consideration"
              and by_term[t].amount]
    if len(prices) < 2:
        return "insufficient", None, values, "수행의무별 개별 판매가격 (또는 구성요소별 대가) 근거"
    return "issue", None, values, None


MONEY_KEYS = {"amount", "contract_amount", "estimated_amount", "expected_recovery", "unrecorded_amount"}


def _number(value: str) -> str | int | float:
    """'45,000,000원'처럼 단위·쉼표가 붙은 숫자도 숫자로 읽는다."""
    text = str(value).replace(",", "").replace("원", "").strip()
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    return value


def check_judgment(raw: dict[str, Any], unit: ReviewUnit, terms: list[ContractTerm],
                   allowed: set[str] | None = None, readings: dict[str, DocumentReading] | None = None,
                   closing: date | None = None,
                   pages: dict[str, dict[int, str]] | None = None) -> tuple[list[Finding], list[str]]:
    """에이전트 판정을 Code로 확인한다. 맡기지 않은 주장의 판정은 버린다. → (통과한 판정, 실패 사유).

    적정·오류는 에이전트가 정하지 않는다. 기간귀속은 에이전트가 고른 충족일을 결산일과, 성격·분류는 에이전트가 답한
    기대 처리를 원장 처리와 Code가 비교해 정한다. 에이전트가 직접 정하는 상태는 자료 부족뿐이다.
    금액 값은 숫자로 읽히고, pages가 주어지면 근거 문서 원문에 있을 때만 남긴다.
    """
    ids = {t.txn_id for t in unit.txns}
    by_term = {t.term_id: t for t in terms}
    short = term_aliases(terms)
    docs = set(unit.documents)
    findings, errors = [], []
    for i, item in enumerate(raw.get("findings") or [], start=1):
        if allowed is not None and item["assertion"] not in allowed:
            continue
        item = {**item, "term_ids": [short.get(t, t) for t in item["term_ids"]],  # 짧은 ID → 실제 term_id
                "price_term_ids": [short.get(t, t) for t in item.get("price_term_ids") or []]}
        problems = []
        if not item["txn_ids"] or not set(item["txn_ids"]) <= ids:
            problems.append(f"거래 {sorted(set(item['txn_ids']) - ids) or '없음'}은 이 검토 단위에 없음")
        if not set(item["term_ids"]) <= set(by_term):
            problems.append(f"근거 조건 {sorted(set(item['term_ids']) - set(by_term))}이 없음")
        # 적용할 조건이 없으면 일반 원칙으로 판단할 수 있다. 성격·분류는 그때 근거 증빙이 있어야 한다
        if item["assertion"] == "classification" and not item["term_ids"] and not item["evidence_files"]:
            problems.append("근거 조건(term_ids)이나 근거 증빙(evidence_files)이 필요함")
        if item["assertion"] == "valuation" and not item["evidence_files"]:
            problems.append("평가에는 근거 증빙(evidence_files)이 필요함")
        if not set(item["evidence_files"]) <= docs:
            problems.append(f"증빙 {sorted(set(item['evidence_files']) - docs)}은 이 검토 단위의 문서가 아님")
        missing = (item.get("missing_item") or "").strip()
        if item["status"] != "insufficient":
            missing = ""  # 자료 부족이 아니면 상태는 Code가 정하므로, 덧붙인 요청 자료는 버린다
        elif not missing:
            problems.append("자료 부족이면 missing_item이 필요함")
        values = {v["name"]: _number(v["value"]) for v in item["values"] if v["name"] in VALUE_KEYS}
        text = "\n".join("\n".join((pages or {}).get(f, {}).values())
                         for f in [*item["evidence_files"], *unit.contract_files])
        for k in [k for k in values if k in MONEY_KEYS]:  # 숫자가 아니거나 원문에 없는 금액은 버린다
            if not isinstance(values[k], int) or (pages is not None and not has_value(text, values[k])):
                del values[k]
        calc = None
        groups = [(list(dict.fromkeys(item["txn_ids"])), item["status"])]
        decided = not problems and item["status"] != "insufficient"
        if decided and item["assertion"] == "cutoff" and closing:
            groups, problem = _cutoff_status(item, values, unit, terms, readings or {}, closing)
            problems += [problem] if problem else []
            calc = "full"
        elif decided and item["assertion"] == "classification":
            status, problem, treatment, need = _classification_status(item, unit, terms, readings or {}, closing)
            problems += [problem] if problem else []
            groups, values = [(groups[0][0], status)], {**values, **treatment}
            if need:  # 판정에 필요한 값이 없으면 오류가 아니라 자료 부족
                missing, values = need, {}
            same = treatment.get("expected_treatment") == treatment.get("recorded_treatment")
            calc = "allocate" if treatment.get("split_required") and same else "reclassify"
        elif decided and item["assertion"] == "completeness":
            # 원장에 없는 이행: 금액이 근거 증빙 원문에 있을 때만 오류 의심 (위에서 원문에 없는 금액은 버렸다)
            if not item["evidence_files"]:
                problems.append("완전성에는 근거 증빙(evidence_files)이 필요함")
            found = isinstance(values.get("unrecorded_amount"), int)
            groups = [(groups[0][0], "issue" if found else "ok")]
            values = {"unrecorded_amount": values["unrecorded_amount"]} if found else {}
            calc = "unrecorded"
        elif decided and item["assertion"] == "valuation":
            if item.get("adjustment_required") is None:
                problems.append("평가에는 adjustment_required가 필요함")
            need = bool(item.get("adjustment_required"))
            groups, values = [(groups[0][0], "issue" if need else "ok")], {**values, "adjustment_required": need}
            calc = "allowance"
            by_id = {t.txn_id: t for t in unit.txns}
            if all(by_id[i].ledger == "AR" for i in groups[0][0] if i in by_id):
                values["receivable_amount"] = sum(by_id[i].amount for i in groups[0][0] if i in by_id)
        if problems:
            errors.append(f"판정 {i}: " + "; ".join(problems))
            continue
        summary = item["summary"]
        if "expected_treatment" in values and item["assertion"] == "classification":
            head = f"기대 처리 {TREATMENT_LABELS[str(values['expected_treatment'])]}" + (
                " (수행의무별 분리)" if values["split_required"] else "")
            summary = f"{head} / 원장 {TREATMENT_LABELS[str(values['recorded_treatment'])]} — {summary}"
        if missing and item["status"] != "insufficient":
            summary = f"판정에 필요한 값이 없음 ({missing}) — {summary}"
        if "adjustment_required" in values and item["assertion"] == "valuation":
            head = "충당·감액 반영 검토 필요" if values["adjustment_required"] else "충당·감액 불필요"
            summary = f"{head} — {summary}"
        sources: dict[str, str] = {}
        if (day := _iso(values.get("condition_date"))) and (src := date_source(day, unit, terms, readings or {})):
            sources["condition_date"] = src
        for k in ("unrecorded_amount", "estimated_amount", "expected_recovery"):  # 금액이 나온 근거 증빙
            if k in values and item["evidence_files"]:
                sources[k] = item["evidence_files"][0]
        # 배분 가격 조건은 금액이 적힌 대가 조건만 (없으면 계산 노드가 개별 판매가격을 자료요청한다)
        prices = [t for t in item["price_term_ids"] if t in by_term and by_term[t].category == "consideration"
                  and by_term[t].amount] if calc == "allocate" else []
        term_ids = list(dict.fromkeys([t for t in item["term_ids"] if t in by_term] + prices))
        for txn_ids, status in groups:
            findings.append(Finding(
                assertion=item["assertion"], status=status, txn_ids=txn_ids, summary=summary,
                decided_by="agent", term_ids=term_ids, evidence=[by_term[t].quote for t in term_ids],
                documents=item["evidence_files"], values=values, missing_item=missing or None,
                calc=calc if status == "issue" else None, sources=sources,
                price_term_ids=prices if status == "issue" else [],
            ))
    return findings, errors


def judge_unit(unit: ReviewUnit, targets: list[ContractTerm], terms: list[ContractTerm],
               readings: dict[str, DocumentReading], code_findings: list[Finding], cfg: dict[str, Any],
               ask: Ask, closing: date | None = None, references: list[str] | None = None,
               pages: dict[str, dict[int, str]] | None = None) -> tuple[list[Finding], str | None, float]:
    """→ (통과한 판정, 사람 검토 사유 또는 None, 비용). 검증 실패분만 다시 묻는다.

    references: 감사 기준 등 외부 근거(RAG). 아직 연결하지 않았고, 주어지면 프롬프트에 함께 넣는다.
    """
    usd, errors, findings = 0.0, [], []
    for _ in range(cfg["judge_retries"] + 1):
        try:
            prompt = judge_prompt(unit, targets, terms, readings, code_findings, errors, references)
            raw, cost = ask(cfg["prompts"]["judge"], prompt, JUDGE_SCHEMA, "contract_judgment")
        except Exception as exc:  # noqa: BLE001
            return findings, f"쟁점 검토 호출 실패 ({type(exc).__name__})", usd
        usd += cost
        # 매번 전체를 다시 답하므로 마지막 답만 쓴다
        findings, errors = check_judgment(raw, unit, terms, allowed_assertions(targets), readings, closing, pages)
        if not errors:
            return findings, None, usd
    return findings, "쟁점 검토 일부가 Code 검증을 통과하지 못함: " + " / ".join(errors[:3]), usd
