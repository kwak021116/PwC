"""Code 판정: 숫자 비교로 끝나는 주장(발생·정확성·기간귀속·완전성)을 판정한다. 문서 형식과 무관하다.

계약 유형별 규칙을 두지 않는다. 에이전트가 옮긴 조건(trigger·amount·rate·기간)과 사건(event·date)만 비교한다.
Code로 판정할 수 없는 조건(권리·의무, 기간 안분 등)은 judgment_targets로 넘긴다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from ..contract_review_schema import TRIGGER_LABELS, ContractTerm, DocumentReading, EvidenceEvent, Finding
from ..matching_schema import TxnMatch
from ..schema import Transaction
from .reading import has_value

POINT_TRIGGERS = {"order", "shipment", "delivery", "acceptance", "completion"}  # 날짜 하나로 정해지는 인식 시점


@dataclass
class ReviewUnit:
    """검토 단위: 계약 묶음 하나, 또는 계약서 없이 증빙만 있는 거래처 하나."""

    review_id: str
    contract_no: str | None
    counterparty_names: list[str]
    txns: list[Transaction]
    matches: dict[str, TxnMatch]
    contract_files: list[str] = field(default_factory=list)
    evidence_files: list[str] = field(default_factory=list)
    own_files: list[str] = field(default_factory=list)  # 이 검토 단위에만 연결된 증빙

    @property
    def documents(self) -> list[str]:
        return self.contract_files + self.evidence_files


def _evidence_of(unit: ReviewUnit, t: Transaction) -> list[str]:
    return [d.file_name for d in unit.matches[t.txn_id].documents if d.role == "evidence"]


# ── 발생 ─────────────────────────────────────────────────────────────
def check_occurrence(unit: ReviewUnit) -> list[Finding]:
    out = []
    for t in unit.txns:
        files = _evidence_of(unit, t)
        if files:
            out.append(Finding(assertion="occurrence", status="ok", txn_ids=[t.txn_id], decided_by="code",
                               summary=f"이행 증빙 {len(files)}건 연결", documents=files))
        else:
            out.append(Finding(assertion="occurrence", status="insufficient", txn_ids=[t.txn_id], decided_by="code",
                               summary="계약서는 있으나 이행을 확인하는 증빙이 연결되지 않음",
                               missing_item="이행 증빙 (명세서·인수·검수·작업완료 확인 등)"))
    return out


# ── 정확성 ───────────────────────────────────────────────────────────
def check_accuracy(unit: ReviewUnit, pages: dict[str, dict[int, str]], readings: dict[str, DocumentReading],
                   terms: list[ContractTerm], tolerance: int = 0, vat_rate: float = 0.1) -> list[Finding]:
    """원장 단가를 계약 단가와, 원장 금액(공급가액)을 증빙 금액과 대조한다.

    증빙에는 부가세를 더한 합계만 적히기도 하므로 공급가액 × (1 + 부가세율)도 같은 금액으로 본다.
    차이가 tolerance(원) 이하이면 같은 금액으로 본다 (단수 처리 차이).
    """
    all_prices = [p for p in terms if p.consideration == "unit_price" and p.amount]
    out = []

    def same(a: int, b: int) -> bool:
        return abs(a - b) <= tolerance or abs(a - round(b * (1 + vat_rate))) <= tolerance

    for t in unit.txns:
        # 거래 금액보다 큰 '단가', 수량이 여럿인데 거래 금액 이상인 '단가'는 총액을 단가로 잘못 읽은 것이다
        many = (t.quantity or 1) > 1
        prices = [p for p in all_prices if p.amount < t.amount or (not many and p.amount == t.amount)]  # type: ignore[operator]
        if prices and t.unit_price and all(abs(p.amount - t.unit_price) > tolerance for p in prices):
            out.append(Finding(assertion="accuracy", status="issue", txn_ids=[t.txn_id], decided_by="code",
                               term_ids=[p.term_id for p in prices], evidence=[p.quote for p in prices],
                               summary=f"원장 단가 {t.unit_price:,}원이 계약 단가 "
                                       f"{', '.join(f'{p.amount:,}' for p in prices)}원과 다름",
                               values={"ledger_unit_price": t.unit_price, "contract_unit_price": prices[0].amount,
                                       "quantity": t.quantity or 0},
                               calc="unit_price_diff", sources={"contract_unit_price": prices[0].term_id}))
        files = _evidence_of(unit, t)
        if not files:
            continue  # 발생에서 이미 자료 부족
        text = {f: "\n".join(pages.get(f, {}).values()) for f in files}
        found = [f for f in files if has_value(text[f], t.amount)]
        with_vat = [f for f in files if f not in found and has_value(text[f], round(t.amount * (1 + vat_rate)))]
        by_sum = any(b.method == "period_sum" for b in unit.matches[t.txn_id].basis)
        by_price = bool(t.quantity) and any(p.amount * t.quantity == t.amount for p in prices)  # type: ignore[operator]
        # 계약 총액이 하나로 정해진 계약을 한 번에 기록했으면 계약 금액과 대조한다 (증빙에 금액이 없는 일회성 계약)
        total = contract_amount(terms)
        by_contract = total is not None and len(unit.txns) == 1 and same(total, t.amount)
        close = [e for e in txn_events(unit, t, readings) if e.amount and not e.period_to and same(e.amount, t.amount)]
        if found or with_vat or by_sum or by_price or close or by_contract:
            where = (", ".join(found) if found else f"부가세 포함 합계, {', '.join(with_vat)}" if with_vat
                     else "기간 합계 문서" if by_sum else "계약 단가 × 수량" if by_price
                     else f"계약 금액 {total:,}원" if by_contract
                     else f"증빙 금액 {close[0].amount:,}원, 허용 차이 {tolerance:,}원 이내")
            out.append(Finding(assertion="accuracy", status="ok", txn_ids=[t.txn_id], decided_by="code",
                               summary=f"원장 금액 {t.amount:,}원이 증빙에서 확인됨 ({where})",
                               documents=found or with_vat))
            continue
        # 증빙에 이 거래의 금액이 따로 적혀 있는데 원장과 다르면 오류 의심 (사건이 여럿이면 수량이 같은 것만)
        # 기간 합계 금액은 거래 한 건과 비교하지 않는다
        priced = [e for e in txn_events(unit, t, readings) if e.amount and not e.period_to]
        if priced:
            shown = sorted({e.amount for e in priced})
            listed = ", ".join(f"{a:,}" for a in shown)
            src = next(e.quote.file_name for e in priced if e.amount == shown[0])
            out.append(Finding(assertion="accuracy", status="issue", txn_ids=[t.txn_id], decided_by="code",
                               evidence=[e.quote for e in priced][:3],
                               summary=f"원장 금액 {t.amount:,}원이 증빙 금액 {listed}원과 다름",
                               values={"ledger_amount": t.amount, "evidence_amount": shown[0]},
                               calc="amount_diff", sources={"evidence_amount": src}))
        else:
            out.append(Finding(assertion="accuracy", status="insufficient", txn_ids=[t.txn_id], decided_by="code",
                               summary=f"원장 금액 {t.amount:,}원이 연결된 증빙에 적혀 있지 않음",
                               missing_item=f"거래 금액 {t.amount:,}원을 확인할 수 있는 증빙 (명세서·송장 등)"))
    return out


# ── 기간귀속 ─────────────────────────────────────────────────────────
def recognition_terms(contract_terms: list[ContractTerm], common_terms: list[ContractTerm]) -> list[ContractTerm]:
    """계약서의 인식 시점 조건. 없으면 회계정책의 조건."""
    own = [t for t in contract_terms if t.category == "recognition" and t.trigger]
    return own or [t for t in common_terms if t.category == "recognition" and t.trigger]


STAGE = {"order": 1, "shipment": 2, "delivery": 3, "acceptance": 4, "completion": 4}  # 뒤 단계는 앞 단계를 포함
ROW_WINDOW_DAYS = 14  # 한 행의 사건(출하·수령 등)으로 함께 볼 날짜 간격


def txn_event_sources(unit: ReviewUnit, t: Transaction,
                      readings: dict[str, DocumentReading]) -> list[tuple[str, EvidenceEvent]]:
    """이 거래의 이행 사건과 그 문서.

    문서에 여러 거래가 있으면 금액·수량이 같은 행, 그중 거래일에 가까운 행으로 좁힌다.
    """
    return [(f, e) for f in _evidence_of(unit, t)  # 행 좁히기는 문서마다 따로 한다
            for e in txn_events_from(readings[f].events if f in readings else [], t)]


def txn_events(unit: ReviewUnit, t: Transaction, readings: dict[str, DocumentReading]) -> list[EvidenceEvent]:
    return [e for _, e in txn_event_sources(unit, t, readings)]


def txn_events_from(events: list[EvidenceEvent], t: Transaction) -> list[EvidenceEvent]:
    """문서 한 건의 사건 중 이 거래의 것. 금액 행이 둘 이상이거나 수량이 서로 다른 문서(여러 거래 목록)만 좁힌다."""
    several = sum(1 for e in events if e.amount) >= 2 or len({e.quantity for e in events if e.quantity}) >= 2
    if not several:
        return events  # 한 거래(또는 한 기간)를 다루는 문서: 금액 없는 사건(남은 기간·검수 등)도 모두 이 거래의 것
    same = [e for e in events if e.amount and e.amount == t.amount]
    same = same or [e for e in events if e.quantity and t.quantity and e.quantity == t.quantity]
    if not same and any(e.amount for e in events):
        return []  # 금액이 적힌 행 중 이 거래와 맞는 행이 없다
    events = same or events
    nearest = min(abs((e.date - t.date).days) for e in events)
    return [e for e in events if abs((e.date - t.date).days) <= nearest + ROW_WINDOW_DAYS]


CUSTOMER_SIDE = {"delivery", "acceptance", "completion"}  # 고객이 받았거나 일이 끝났음을 보여 주는 사건
DONE = {"acceptance", "completion"}  # 일이 모두 끝났음을 보여 주는 사건


def contract_amount(terms: list[ContractTerm]) -> int | None:
    """계약 총액: 종류를 정하지 않은 대가 조건의 금액이 하나뿐일 때만 (여러 개면 무엇이 총액인지 모른다)."""
    amounts = {t.amount for t in terms if t.category == "consideration" and t.amount
               and t.consideration in (None, "other")}
    return amounts.pop() if len(amounts) == 1 else None


def _amount_term(terms: list[ContractTerm], amount: int | None) -> str | None:
    """그 금액이 적힌 대가 조건의 번호 (계산 노드가 값의 출처를 다시 찾을 수 있게)."""
    return next((t.term_id for t in terms if t.category == "consideration" and t.amount == amount), None)


def _months(start: date, end: date) -> int | None:
    """월 초에 시작해 월말에 끝나는 기간의 개월 수. 아니면 None (일할 대상)."""
    if start.day != 1 or (end + timedelta(days=1)).day != 1:
        return None
    return (end.year - start.year) * 12 + end.month - start.month + 1


def period_values(t: Transaction, all_terms: list[ContractTerm], periods: list[EvidenceEvent],
                  crossing: list[EvidenceEvent], closing: date,
                  tolerance: int = 0) -> tuple[dict[str, str | int], dict[str, str]]:
    """기간 안분 이연에 필요한 값과 출처. → (values, sources).

    증빙의 기간은 결산일 후 남은 부분만 적혀 있기도 하므로, 전체 기간은 이 거래일을 덮는 계약 조건의 기간에서 정한다
    (인식 조건의 기간이 계약 기간보다 우선). 없으면 증빙 기간의 처음과 끝을 쓴다.
    기간 단가는 '단가 × 기간 수 = 거래 금액'이 맞는 대가 조건이 있을 때만 적는다 (검산용).
    """
    covering = [x for x in all_terms if x.period_from and x.period_to and x.period_from <= t.date <= x.period_to]
    covering.sort(key=lambda x: (x.category != "recognition", x.period_from))
    values: dict[str, str | int] = {}
    sources: dict[str, str] = {}
    if covering:
        start, end = covering[0].period_from, covering[0].period_to
        sources |= {"period_from": covering[0].term_id, "period_to": covering[0].term_id}
    else:
        start = min(e.period_from or e.date for e in periods)
        end = max(e.period_to for e in periods)  # type: ignore[type-var]
        sources |= {"period_from": periods[0].quote.file_name, "period_to": periods[0].quote.file_name}
    values |= {"period_from": start.isoformat(), "period_to": end.isoformat()}  # type: ignore[union-attr]
    if crossing:
        after = max(closing + timedelta(days=1), min(e.period_from or e.date for e in crossing))
        values |= {"after_from": after.isoformat(), "after_to": max(e.period_to for e in crossing).isoformat()}  # type: ignore[type-var]
        sources |= {"after_from": crossing[0].quote.file_name, "after_to": crossing[0].quote.file_name}
    counts = {"month": _months(start, end), "day": (end - start).days + 1}  # type: ignore[operator]
    for unit, n in counts.items():
        price = next((x for x in all_terms if x.category == "consideration" and x.amount and n
                      and x.amount < t.amount and abs(x.amount * n - t.amount) <= tolerance), None)
        if price:
            values |= {"period_price": price.amount, "period_unit": unit}  # type: ignore[dict-item]
            sources["period_price"] = price.term_id
            break
    return values, sources


def _cutoff_by_progress(unit: ReviewUnit, terms: list[ContractTerm], readings: dict[str, DocumentReading],
                        closing: date, total: int | None, tolerance: int = 0,
                        all_terms: list[ContractTerm] | None = None) -> list[Finding]:
    """진행 정도에 따라 기간에 걸쳐 인식하는 계약: 결산일까지 기록한 금액을 계약 총액 × 진행률과 비교한다.

    금액 계산 자체는 계산 노드가 한다. 여기서는 기록액이 진행률로 인식할 수 있는 금액을 넘는지만 본다.
    """
    recorded = [t for t in unit.txns if t.date <= closing]
    if not recorded:
        return []
    ids, term_ids = [t.txn_id for t in recorded], [t.term_id for t in terms]
    events = list({id(e): e for t in recorded for e in txn_events(unit, t, readings)}.values())
    to_date = sum(t.amount for t in recorded)
    base = {"closing_date": closing.isoformat(), "recorded_to_date": to_date}
    done = [e for e in events if e.event in DONE and e.date <= closing]
    if done:
        day = min(e.date for e in done)
        return [Finding(assertion="cutoff", status="ok", txn_ids=ids, decided_by="code", term_ids=term_ids,
                        evidence=[e.quote for e in done][:3], summary=f"진행 기준 계약이며 {day}에 이행 완료",
                        values={**base, "condition_date": day.isoformat()})]
    reports = sorted((e for e in events if e.progress_rate is not None and e.date <= closing), key=lambda e: e.date)
    if not reports or total is None:
        need = "결산일 기준 진행률을 확인할 수 있는 자료 (투입원가·산출 측정 등)" if not reports else "계약 총액"
        return [Finding(assertion="cutoff", status="insufficient", txn_ids=ids, decided_by="code", term_ids=term_ids,
                        summary="진행 정도에 따라 인식하는 계약이나, 결산일까지 인식할 금액을 정할 값이 없음",
                        missing_item=need)]
    last = reports[-1]
    rate = last.progress_rate or 0.0
    allowed = round(total * rate)
    values = {**base, "progress_rate": rate, "contract_amount": total, "condition_date": last.date.isoformat()}
    sources = {"progress_rate": last.quote.file_name, "condition_date": last.quote.file_name}
    if src := _amount_term(all_terms or terms, total):
        sources["contract_amount"] = src
    if to_date - allowed > tolerance:
        status = "issue"
        summary = (f"결산일까지 {to_date:,}원을 기록했으나 진행률 {rate:.0%} 기준 인식 가능액은 "
                   f"약 {allowed:,}원 → 초과분 이연 검토")
    else:
        status, summary = "ok", f"기록액 {to_date:,}원이 진행률 {rate:.0%} 기준 인식 가능액 이내"
    return [Finding(assertion="cutoff", status=status, txn_ids=ids, decided_by="code", term_ids=term_ids,
                    evidence=[last.quote], summary=summary, values=values, sources=sources,
                    calc="progress_excess" if status == "issue" else None)]


def _cutoff_without_condition(unit: ReviewUnit, readings: dict[str, DocumentReading],
                              closing: date) -> list[Finding]:
    """적힌 인식 조건이 없을 때의 일반 원칙.

    고객 쪽 사건(수령·검수·완료)이 결산일 전에 확인되면 어떤 조건이든 충족된 것이므로 적정, 이행 사건이 모두 결산일 후면
    오류 의심. 출고·선적만 있으면 고객에게 넘어간 날을 알 수 없으므로 판단을 보류하고 조건을 요청한다.
    """
    out = []
    for t in unit.txns:
        events = [e for e in txn_events(unit, t, readings) if e.event in POINT_TRIGGERS]
        done = [e for e in events if e.event in CUSTOMER_SIDE and e.date <= closing]
        quotes = [e.quote for e in (done or events)][:3]
        if done:
            day = min(e.date for e in done)
            out.append(Finding(assertion="cutoff", status="ok", txn_ids=[t.txn_id], decided_by="code",
                               evidence=quotes,
                               summary=f"조건 미기재 — {TRIGGER_LABELS[done[0].event]} {day}이 결산일 전"))
        elif events and t.date <= closing and min(e.date for e in events) > closing:
            day = min(e.date for e in events)
            out.append(Finding(assertion="cutoff", status="issue", txn_ids=[t.txn_id], decided_by="code",
                               evidence=quotes, summary=f"{t.date}에 기록했으나 이행 사건이 모두 결산일 후({day}~)",
                               values={"recorded_date": t.date.isoformat(), "closing_date": closing.isoformat(),
                                       "amount": t.amount, "condition_date": day.isoformat()},
                               calc="full", sources={"condition_date": min(events, key=lambda e: e.date)
                                                     .quote.file_name}))
        else:
            seen = sorted({(e.date, TRIGGER_LABELS[e.event]) for e in events})
            facts = ", ".join(f"{label} {d}" for d, label in seen) or "이행 사건 없음"
            out.append(Finding(assertion="cutoff", status="insufficient", txn_ids=[t.txn_id], decided_by="code",
                               evidence=quotes,
                               summary=f"인식 시점 조건이 없어 판단 보류 (기록 {t.date}, 증빙: {facts})",
                               missing_item="수익·비용 인식 시점 조건이 적힌 계약서 또는 회계정책"))
    return out


def check_cutoff(unit: ReviewUnit, terms: list[ContractTerm], readings: dict[str, DocumentReading],
                 closing: date, total: int | None = None, tolerance: int = 0,
                 all_terms: list[ContractTerm] | None = None) -> list[Finding]:
    """인식 조건이 충족된 날(또는 용역 기간 끝)을 결산일·기록일과 비교한다.

    조건이 여러 단계(인도 후 검수 등)면 가장 뒤 단계가 충족돼야 인식한다. 앞 단계 사건이 이미 결산일 후라면
    뒤 단계도 결산일 후이므로 오류 의심이다.
    """
    if not terms:
        return _cutoff_without_condition(unit, readings, closing)
    triggers = {t.trigger for t in terms}
    points = triggers & POINT_TRIGGERS
    service = "service_period" in triggers
    if "progress" in triggers and not points:
        return _cutoff_by_progress(unit, terms, readings, closing, total, tolerance, all_terms)
    if not points and not service:
        return []  # 'other'만 있으면 에이전트 판단으로
    required = max(STAGE[p] for p in points) if points else None
    label = TRIGGER_LABELS[max(points, key=STAGE.__getitem__)] if points else TRIGGER_LABELS["service_period"]
    term_ids = [t.term_id for t in terms]
    out = []

    every = all_terms or terms

    def add(t: Transaction, status: str, summary: str, events: list[EvidenceEvent], missing: str | None = None,
            extra: dict[str, str | int] | None = None, sources: dict[str, str] | None = None) -> None:
        values = {"recorded_date": t.date.isoformat(), "closing_date": closing.isoformat(), "amount": t.amount,
                  **(extra or {})} if status != "insufficient" else {}
        if status == "issue" and "condition_date" in values and not sources:
            sources = {"condition_date": next((e.quote.file_name for e in events
                                                if e.date.isoformat() == values["condition_date"]),
                                               events[0].quote.file_name)}
        calc = ("prorate" if "period_to" in values else "full") if status == "issue" else None
        out.append(Finding(assertion="cutoff", status=status, txn_ids=[t.txn_id], decided_by="code",
                           term_ids=term_ids, evidence=[e.quote for e in events][:3], summary=summary,
                           missing_item=missing, values=values, calc=calc,
                           sources={k: v for k, v in (sources or {}).items() if k in values}))

    for t in unit.txns:
        events = txn_events(unit, t, readings)
        periods = [e for e in events if e.period_to]
        # 용역·이용 기간에만 적용한다 (검수·시험 기간 등은 대가의 기간이 아니다)
        crossing = [e for e in periods if e.event == "service_period" and e.period_to > closing]  # type: ignore[operator]
        if crossing and t.date <= closing:  # 조건과 무관하게, 대가의 기간이 결산일을 넘으면 그 뒤 기간분은 다음 해 몫
            start = min(e.period_from or e.date for e in crossing)
            end = max(e.period_to for e in crossing)  # type: ignore[type-var]
            values, sources = period_values(t, every, periods, crossing, closing, tolerance)
            add(t, "issue", f"{t.date}에 기록했으나 증빙상 대가의 기간이 결산일 후 {end}까지 걸침 ({start}~) "
                            "→ 결산일 후 기간분 이연 검토", crossing, extra=values, sources=sources)
            continue
        if service and periods:
            start = min(e.period_from or e.period_to for e in periods)
            end = max(e.period_to for e in periods)  # type: ignore[type-var]
            if end <= closing:
                add(t, "ok", f"용역·이용 기간 {start}~{end}이 결산일 전에 끝남", periods)
            elif t.date <= closing:
                values, sources = period_values(t, every, periods, [e for e in periods if e.period_to > closing],  # type: ignore[operator]
                                                closing, tolerance)
                add(t, "issue", f"{t.date}에 전액 기록했으나 용역·이용 기간이 결산일 후 {end}까지 이어짐 "
                             "→ 결산일 후 기간분 이연 검토", periods, extra=values, sources=sources)
            continue
        if required is None:
            # 기간 경과 조건인데 증빙에 기간 없이 제공 사실(완료·수령 등)만 있으면, 그 날짜까지 제공된 것으로 본다
            provided = [e for e in events if e.event in CUSTOMER_SIDE]
            if provided and max(e.date for e in provided) <= closing:
                add(t, "ok", f"용역 제공 확인 {max(e.date for e in provided)}이 결산일 전", provided)
            elif provided and t.date <= closing and min(e.date for e in provided) > closing:
                day = min(e.date for e in provided)
                add(t, "issue", f"{t.date}에 기록했으나 용역 제공 확인은 결산일 후 {day}", provided,
                    extra={"condition_date": day.isoformat()})
            continue  # 그 밖에 기간이 문장으로만 적혀 있으면 에이전트가 판단한다 (run에서 판단 대상으로 넘김)
        # 작업 완료 조건이면, 용역을 제공했다는 확인(월별·연간 이행 확인 등)도 그 날(기간이면 기간 끝)의 완료로 본다
        by_period = "completion" in points and "acceptance" not in points
        done = [e for e in events if STAGE.get(e.event, 0) >= required
                or (by_period and e.event == "service_period")]
        if done:
            day, last = min(e.date for e in done), max(e.date for e in done)
            if day <= closing < last and t.date <= closing:
                # 같은 단계 증빙의 날짜가 결산일 앞뒤로 갈리면 결론이 바뀌는 상충이다. 어느 쪽도 고르지 않는다
                add(t, "insufficient", f"{label} 증빙끼리 날짜가 결산일 앞뒤로 다름 ({day} / {last}) — 상충", done,
                    f"{label} 일자가 서로 다른 증빙 중 유효한 것을 확인할 자료 (최종본·정정 사유)")
                continue
            if day <= closing or t.date > closing:
                add(t, "ok", f"{label} 조건 충족일 {day}이 결산일 {closing} 이전", done)
            else:
                add(t, "issue", f"{t.date}에 기록했으나 인식 조건인 {label}은 결산일 후 {day}에 충족", done,
                    extra={"condition_date": day.isoformat()})
            continue
        before = [e for e in events if 0 < STAGE.get(e.event, 0) < required]
        # 결산일 이후 날짜에 아직 끝나지 않았다고 적힌 진행 보고도, 조건이 결산일 후에 충족된다는 근거다
        unfinished = [e for e in events if e.event == "progress" and e.date >= closing]
        if before and min(e.date for e in before) > closing and t.date <= closing:
            day = min(e.date for e in before)
            first = TRIGGER_LABELS[min(before, key=lambda e: e.date).event]
            add(t, "issue", f"{t.date}에 기록했으나 {label}의 앞 단계({first})부터 결산일 후 {day}",
                before, extra={"condition_date": day.isoformat()})
        elif unfinished and t.date <= closing:
            day = min(e.date for e in unfinished)
            add(t, "issue", f"{t.date}에 기록했으나 {day} 진행 보고에서도 아직 {label} 전", unfinished)
        elif not service:  # 기간 경과 조건도 함께 있으면 에이전트가 증빙 문장을 읽고 판단한다
            reports = [e for e in events if e.event == "progress"]
            note = f" ({max(e.date for e in reports)} 진행 보고까지 미완료)" if reports else ""
            add(t, "insufficient", f"인식 조건은 {label}이나, 그 날짜를 적은 증빙이 없음{note}", events,
                f"{label} 일자를 확인할 수 있는 증빙")
    return out


# ── 완전성 (대가 조건) ────────────────────────────────────────────────
def _in_term(t: Transaction, term: ContractTerm, period: tuple[date | None, date | None]) -> bool:
    start, end = term.period_from or period[0], term.period_to or period[1]
    return (start is None or t.date >= start) and (end is None or t.date <= end)


def contract_period(terms: list[ContractTerm]) -> tuple[date | None, date | None]:
    p = next((t for t in terms if t.category == "period" and t.period_from and t.period_to), None)
    return (p.period_from, p.period_to) if p else (None, None)


def check_consideration(unit: ReviewUnit, terms: list[ContractTerm]) -> list[Finding]:
    """한도·판매장려금처럼 금액 기준이 있는 조건을 원장 실적과 비교한다."""
    out = []
    period = contract_period(terms)
    ids = [t.txn_id for t in unit.txns]
    for term in terms:
        if term.consideration not in ("limit", "volume_incentive"):
            continue
        inside = [t for t in unit.txns if _in_term(t, term, period)]
        total = sum(t.amount for t in inside)
        base = {"total_amount": total, "transactions": len(inside)}
        if term.consideration == "limit":
            if term.amount is None:
                continue  # 금액이 없는 한도 문구("한도 내에서" 등)는 비교할 기준이 아니다
            if total > term.amount:
                out.append(Finding(assertion="completeness", status="issue", txn_ids=[t.txn_id for t in inside],
                                   decided_by="code", term_ids=[term.term_id], evidence=[term.quote],
                                   summary=f"계약 기간 거래 합계 {total:,}원이 한도 {term.amount:,}원을 넘음",
                                   values={**base, "limit": term.amount, "excess": total - term.amount},
                                   calc="limit_excess", sources={"limit": term.term_id}))
            else:
                out.append(Finding(assertion="completeness", status="ok", txn_ids=ids, decided_by="code",
                                   term_ids=[term.term_id], evidence=[term.quote],
                                   summary=f"계약 기간 거래 합계 {total:,}원이 한도 {term.amount:,}원 이내",
                                   values={**base, "limit": term.amount}))
            continue
        if term.amount is None or term.rate is None:
            out.append(Finding(assertion="completeness", status="insufficient", txn_ids=ids, decided_by="code",
                               term_ids=[term.term_id],
                               summary="판매장려금 등 조건이 있으나 기준금액·율을 원문에서 확인 못 함",
                               missing_item="장려금 기준금액과 율이 적힌 계약 조항"))
            continue
        if total <= term.amount:
            out.append(Finding(assertion="completeness", status="ok", txn_ids=ids, decided_by="code",
                               term_ids=[term.term_id], evidence=[term.quote],
                               summary=f"기간 실적 {total:,}원이 기준 {term.amount:,}원 이하 → 지급 의무 없음",
                               values={**base, "threshold": term.amount, "rate": term.rate}))
            continue
        basis = total - term.amount if term.base == "excess" else total
        obligation = round(basis * term.rate)
        out.append(Finding(
            assertion="completeness", status="issue", txn_ids=[t.txn_id for t in inside], decided_by="code",
            term_ids=[term.term_id], evidence=[term.quote],
            summary=(f"기간 실적 {total:,}원이 기준 {term.amount:,}원을 넘어 "
                     f"약 {obligation:,}원의 의무가 생긴 것으로 보임. "
                     "회계 반영(부채·매출 차감) 여부 확인 필요"),
            values={**base, "threshold": term.amount, "rate": term.rate, "base": term.base or "total",
                    "obligation": obligation},
            calc="incentive", sources={"threshold": term.term_id, "rate": term.term_id}))
    return out


# ── 에이전트에게 넘길 조건 ────────────────────────────────────────────
JUDGED_RIGHTS = {"consignment", "repurchase", "lease", "deposit", "capital_improvement", "multiple_obligations",
                 "other"}


def judgment_targets(terms: list[ContractTerm], recognition: list[ContractTerm]) -> list[ContractTerm]:
    """Code로 판정할 수 없는 조건: 회계 성격을 바꾸는 권리·의무, 날짜·기간으로 정해지지 않는 인식 시점."""
    targets = [t for t in terms if t.category == "right_obligation" and t.right in JUDGED_RIGHTS]
    if recognition and not {t.trigger for t in recognition} & (POINT_TRIGGERS | {"service_period", "progress"}):
        targets += [t for t in recognition if t not in targets]
    return targets
