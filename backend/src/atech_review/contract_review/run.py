"""2번 계약·증빙 검토 실행 진입점 (LangGraph 노드와 CLI가 함께 쓴다)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from llm_runtime import ask_json, reset_budget

from ..config import PROJECT_ROOT, load_settings, load_yaml
from ..contract_review_schema import (
    Adjustment,
    BundleReview,
    ContractReviewResult,
    DataRequest,
    DocumentReading,
    Finding,
)
from ..matching.documents import Ask
from ..matching.link import same_party
from ..matching_schema import MatchingResult
from ..schema import Transaction
from .agent import run_agent_review
from .calc import calculate
from .checks import (
    ReviewUnit,
    check_accuracy,
    check_consideration,
    check_cutoff,
    check_occurrence,
    contract_amount,
    judgment_targets,
    recognition_terms,
    txn_events,
)
from .judge import judge_unit, unmatched_events
from .reading import CACHE_DIR, read_documents


class ContractReviewReport(BaseModel):
    """검토 과정 기록 (추적·평가용)."""

    documents_read: int
    failed_documents: list[str] = Field(default_factory=list)
    units: int
    empty_contracts: int = 0  # 거래 0건이라 검토하지 않은 계약 묶음 (사람 검토)
    judged_units: int
    needs_human: int
    dropped_by_source_check: int  # 원문 대조에서 버린 조건·사건·값 수
    llm_usd: float = 0.0
    llm_calls: int = 0  # 묶음 판단 모드의 호출 수 (툴 단계 포함)
    occurrence_rows_shown: dict[str, int] = {}  # 발생 오류에 증빙 행을 보여 준 뒤 유지·철회 수
    seconds: dict[str, float] = Field(default_factory=dict)  # 단계별 걸린 시간


def build_units(txns: list[Transaction], matching: MatchingResult) -> list[ReviewUnit]:
    """계약 묶음은 그대로, 계약서 없이 증빙만 있는 거래는 거래처별로 묶는다.

    거래 0건 계약 묶음은 판정할 거래가 없으므로 검토 단위로 만들지 않는다 (1번 결과에 남아 사람 검토로 간다).
    """
    by_id = {t.txn_id: t for t in txns}
    units = [ReviewUnit(
        review_id=f"계약 {b.contract_no}", contract_no=b.contract_no, counterparty_names=b.counterparty_names,
        txns=b.transactions, matches={m.txn_id: m for m in b.matches},
        contract_files=sorted({d.file_name for d in b.contract_documents}),
        evidence_files=sorted({d.file_name for d in b.evidence_documents}),
    ) for b in matching.bundles if b.transactions]
    groups: dict[str, list] = defaultdict(list)
    for m in matching.unbundled:
        groups[by_id[m.txn_id].counterparty_name].append(m)
    for name, ms in sorted(groups.items()):
        units.append(ReviewUnit(
            review_id=f"증빙만 {name}", contract_no=None, counterparty_names=[name],
            txns=[by_id[m.txn_id] for m in ms], matches={m.txn_id: m for m in ms},
            evidence_files=sorted({d.file_name for m in ms for d in m.documents if d.role == "evidence"}),
        ))
    used = Counter(f for u in units for f in u.evidence_files)
    for u in units:
        u.own_files = [f for f in u.evidence_files if used[f] == 1]
    return units


RECORD_WINDOW_DAYS = 31  # 이행 행과 같은 기록으로 볼 원장 거래일의 범위 (이행 끝 + 이 일수)


def verify_unrecorded(unit: ReviewUnit, findings: list[Finding], txns: list[Transaction], vat_rate: float,
                      readings: dict[str, DocumentReading] | None = None) -> list[Finding]:
    """에이전트가 원장에 없다고 한 이행 금액을 원장 전체에서 찾는다.

    같은 거래처에 그 금액(또는 부가세 포함액)의 거래가 그 이행 시기에 있으면 다른 검토 단위에 기록된 것이므로
    미계상이 아니다. 이행 시기는 맞지 않은 증빙 행의 날짜·기간에서 정하고, 그 행을 찾지 못하면 금액만으로 찾는다
    (매월 같은 금액인 계약은 금액만으로는 어느 달인지 모른다).
    """
    names = unit.counterparty_names
    rows = unmatched_events(unit, readings or {})
    out = []
    for f in findings:
        amount = f.values.get("unrecorded_amount")
        if f.calc != "unrecorded" or not isinstance(amount, int):
            out.append(f)
            continue

        def same(t: Transaction, amount: int = amount) -> bool:
            return any(same_party(n, t.counterparty_name) for n in names) \
                and amount in (t.amount, round(t.amount * (1 + vat_rate)))

        spans = [((e.period_from or e.date), (e.period_to or e.date)) for _, e in rows
                 if e.amount in (amount, round(amount / (1 + vat_rate)))]
        if spans:  # 행마다 그 시기의 원장 거래가 있어야 기록된 것
            hits = []
            for a, b in spans:
                found = [t.txn_id for t in txns if same(t) and a <= t.date <= b + timedelta(days=RECORD_WINDOW_DAYS)]
                if not found:
                    hits = []
                    break
                hits += found
        else:
            hits = [t.txn_id for t in txns if same(t)]
        if not hits:
            out.append(f)
            continue
        out.append(f.model_copy(update={"status": "ok", "calc": None, "values": {}, "sources": {},
                                        "summary": f"원장에 같은 거래처·금액 거래가 있음 ({', '.join(hits[:3])}) — "
                                                   f"{f.summary}"}))
    return out


PERFORMANCE = {"order", "shipment", "delivery", "acceptance", "completion", "service_period"}  # 이행 사건


def settle_cutoff(unit: ReviewUnit, code: list[Finding], agent: list[Finding], readings: dict[str, DocumentReading],
                  closing: date, window: int) -> list[Finding]:
    """④ 기간귀속을 거래마다 하나로 정리한다.

    - 코드 판정이 있는 거래는 코드 판정을 쓴다 (에이전트 답은 코드가 정하지 못한 거래에만).
    - 아직 판정이 없는 거래는 자료 부족.
    - 결산일보다 window일 넘게 앞서 기록했고 이행 사건·기간도 그 전에 끝난 거래는 기간귀속 위험이 없다 → 적정.
    """
    decided = {i for f in code if f.assertion == "cutoff" for i in f.txn_ids}
    kept = []
    for f in agent:
        if f.assertion == "cutoff":
            rest = [i for i in f.txn_ids if i not in decided]
            if not rest:
                continue
            f = f.model_copy(update={"txn_ids": rest})
        kept.append(f)
    findings = code + kept
    decided = {i for f in findings if f.assertion == "cutoff" for i in f.txn_ids}
    left = [t.txn_id for t in unit.txns if t.txn_id not in decided]
    if left:
        findings.append(Finding(assertion="cutoff", status="insufficient", txn_ids=left, decided_by="code",
                                summary="인식 시점을 정할 조건·증빙이 부족해 기간귀속을 판정하지 못함",
                                missing_item="이 거래에 적용되는 인식 조건(인도조건 등)과 그 충족일 증빙"))
    edge = closing - timedelta(days=window)
    by_id = {t.txn_id: t for t in unit.txns}

    def far(i: str) -> bool:
        t = by_id[i]
        # 이행 사건만 본다 (재고 실사·회수 같은 이행 외 사실은 기간귀속의 날짜가 아니다)
        events = [e for e in txn_events(unit, t, readings) if e.event in PERFORMANCE]
        return t.date < edge and all((e.period_to or e.date) < edge for e in events)

    out = []
    for f in findings:
        if f.assertion != "cutoff" or f.status != "insufficient" or not any(far(i) for i in f.txn_ids):
            out.append(f)
            continue
        near = [i for i in f.txn_ids if not far(i)]
        if near:
            out.append(f.model_copy(update={"txn_ids": near}))
        out.append(Finding(assertion="cutoff", status="ok", txn_ids=[i for i in f.txn_ids if far(i)],
                           decided_by="code",
                           summary=f"결산일 {window}일 전보다 앞서 기록했고 이행 사건·기간도 그 전에 끝나 "
                                   "기간귀속 위험이 없음"))
    return out


def review_mode(cfg: dict | None = None) -> str:
    """검토 방식. 환경 변수 ATECH_REVIEW_MODE가 있으면 설정보다 우선한다 (두 방식을 같은 데이터로 비교할 때)."""
    return os.environ.get("ATECH_REVIEW_MODE") or (cfg or load_yaml("contract_review.yaml"))["review_mode"]


def data_requests(matching: MatchingResult, reviews: list[BundleReview],
                  adjustments: list[Adjustment]) -> list[DataRequest]:
    """자료요청: 1번에서 문서가 없는 거래, 자료 부족 판정, 계산 보류. 같은 단위·같은 자료는 한 건으로 묶는다."""
    requests = [DataRequest(txn_ids=[m.txn_id for m in matching.data_requests], item="계약서·이행 증빙",
                            reason="1번 매칭에서 연결된 문서가 없음")] if matching.data_requests else []
    for r in reviews:
        needed: dict[str, list[Finding]] = defaultdict(list)
        for f in r.findings:
            if f.status == "insufficient":
                needed[f.missing_item or ""].append(f)
        requests += [DataRequest(txn_ids=list(dict.fromkeys(t for f in fs for t in f.txn_ids)), item=item,
                                 reason=f"{r.review_id}: {fs[0].summary}") for item, fs in needed.items()]
    pending: dict[tuple[str, str], list[str]] = defaultdict(list)
    for a in adjustments:
        if a.status == "pending":
            pending[(a.review_id, a.missing_item or "")] += a.txn_ids
    requests += [DataRequest(txn_ids=list(dict.fromkeys(ids)), item=item, reason=f"{rid}: 수정 금액 계산 보류")
                 for (rid, item), ids in pending.items()]
    return requests


def run_contract_review(
    txns: list[Transaction], matching: MatchingResult, data_dir: Path, closing: date, *,
    ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR,
) -> tuple[ContractReviewResult, ContractReviewReport]:
    cfg = load_yaml("contract_review.yaml")
    units = build_units(txns, matching)
    if review_mode(cfg) == "agent":  # 묶음 판단 모드: 문서 읽기·코드 판정 없이 묶음 원문으로 판단
        reviews, adjustments, st = run_agent_review(units, txns, matching, data_dir, closing, cfg, ask)
        result = ContractReviewResult(reviews=reviews, data_requests=data_requests(matching, reviews, adjustments),
                                      adjustments=adjustments)
        report = ContractReviewReport(
            documents_read=0, units=len(units), empty_contracts=sum(not b.transactions for b in matching.bundles),
            judged_units=len(units), needs_human=sum(1 for r in reviews if r.needs_human),
            dropped_by_source_check=st["dropped"], llm_usd=round(st["usd"], 6), llm_calls=st["calls"],
            occurrence_rows_shown=st["occurrence_rows_shown"], seconds=st["seconds"])
        return result, report
    names = {f for u in units for f in u.documents} | {d.file_name for d in matching.common_documents}
    t0 = time.perf_counter()
    readings, pages, usd = read_documents(data_dir, names, ask, cache_dir)
    t1 = time.perf_counter()
    common_terms = [t for d in matching.common_documents if d.file_name in readings
                    for t in readings[d.file_name].terms]

    tol = cfg["amount_tolerance"]
    plans = []
    for u in units:
        # 증빙으로 분류된 문서라도 계약 조건이 적혀 있으면(약정서 등) 그 조건을 쓴다
        terms = [t for f in u.documents if f in readings for t in readings[f].terms]
        recognition = recognition_terms(terms, [])
        # 계약 조건이 없으면 일반 원칙으로 판정한다
        cutoff = check_cutoff(u, recognition, readings, closing, contract_amount(terms), tol, terms)
        if not recognition:
            # 일반 원칙으로 정하지 못한 거래는, 회계정책에 인식 조건이 있으면 적용 여부부터 에이전트가 판단한다
            recognition = recognition_terms([], common_terms)
            if recognition:
                cutoff = [f for f in cutoff if f.status != "insufficient"]
        usable = terms + [t for t in recognition if t not in terms]  # 회계정책 조건을 빌려 쓰면 근거로 함께 둔다
        code = (check_occurrence(u) + check_accuracy(u, pages, readings, terms, tol, cfg["vat_rate"]) + cutoff
                + check_consideration(u, terms))
        targets = judgment_targets(terms, recognition)
        covered = {i for f in cutoff for i in f.txn_ids}
        if recognition and any(t.txn_id not in covered for t in u.txns):  # Code가 기간귀속을 정하지 못한 거래
            targets += [t for t in recognition if t not in targets]
        plans.append((u, usable, code, targets))

    def judge(plan: tuple) -> tuple[list[Finding], str | None, float]:
        # 쟁점 검토는 모든 검토 단위에 한다 (코드 조건에 걸린 단위만이 아니라)
        u, usable, code, targets = plan
        context = usable + [c for c in common_terms if c not in usable]  # 회계정책은 모든 판단의 근거로 함께 준다
        return judge_unit(u, targets, context, readings, code, cfg, ask, closing, pages=pages)

    t2 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        judged = list(pool.map(judge, plans))
    t3 = time.perf_counter()

    reviews = []
    for (u, usable, code, _), (agent, human, cost) in zip(plans, judged, strict=True):
        usd += cost
        agent = verify_unrecorded(u, agent, txns, cfg["vat_rate"], readings)
        findings = settle_cutoff(u, code, agent, readings, closing, cfg["cutoff_window_days"])
        failed = [f for f in u.documents if f in readings and readings[f].agent_error]
        if failed and not human:
            human = f"문서를 읽지 못함: {', '.join(failed)}"
        reviews.append(BundleReview(
            review_id=u.review_id, contract_no=u.contract_no, counterparty_names=u.counterparty_names,
            txn_ids=[t.txn_id for t in u.txns], documents=u.documents, terms=usable, findings=findings,
            needs_human=human,
            warnings=[f"{f}: {w}" for f in u.documents if f in readings for w in readings[f].warnings],
        ))

    # ⑤ 계산: 오류 의심마다 수정 금액. 값이 모자라 보류된 계산은 자료요청으로
    adjustments = calculate(reviews, common_terms, txns, closing, cfg["proration"])
    result = ContractReviewResult(reviews=reviews, common_terms=common_terms,
                                  data_requests=data_requests(matching, reviews, adjustments), adjustments=adjustments)
    report = ContractReviewReport(
        documents_read=len(readings),
        failed_documents=sorted(n for n, r in readings.items() if r.agent_error),
        units=len(units), empty_contracts=sum(not b.transactions for b in matching.bundles),
        judged_units=len(plans),
        needs_human=sum(1 for r in reviews if r.needs_human),
        dropped_by_source_check=sum(len(r.warnings) for r in readings.values()), llm_usd=round(usd, 6),
        seconds={"read": round(t1 - t0, 1), "code_checks": round(t2 - t1, 1), "judge": round(t3 - t2, 1)},
    )
    return result, report


def main(argv: list[str] | None = None) -> int:
    from ..intake import run_intake
    from ..matching.run import run_matching

    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="2번 계약·증빙 검토 (1번 매칭부터 실행)")
    p.add_argument("--data-dir", required=True, help="원장·PDF가 있는 입력 폴더 (평가자 전용 폴더는 넣지 않는다)")
    p.add_argument("--no-cache", action="store_true", help="문서 읽기 캐시를 쓰지 않음")
    p.add_argument("--cache-dir", type=Path, default=CACHE_DIR, help="문서 읽기 캐시 폴더 (시간 측정 등에 새 폴더)")
    args = p.parse_args(argv)

    data_dir = Path(args.data_dir).resolve()
    settings = load_settings()
    reset_budget()
    intake = run_intake(data_dir, settings["closing_date"].year)  # 0번 원장 정규화
    for issue in intake.issues:
        print(f"[0번 사람 검토] {issue}")
    txns = intake.txns
    cache = None if args.no_cache else args.cache_dir
    # 문서 읽기는 매칭 결과와 무관하므로 매칭과 동시에 시작해 캐시에 올려 둔다 (캐시가 없으면 미리 읽을 수 없다)
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        prefetch = pool.submit(read_documents, data_dir, None, ask_json, cache) if cache else None
        matching, _ = run_matching(txns, data_dir)
        prefetch_usd = prefetch.result()[2] if prefetch else 0.0
    overlapped = round(time.perf_counter() - started, 1)
    result, report = run_contract_review(txns, matching, data_dir, settings["closing_date"], cache_dir=cache)
    if cache:  # 미리 읽은 비용을 기록에 더한다 (본 실행은 캐시를 썼으므로 0)
        report.llm_usd = round(report.llm_usd + prefetch_usd, 6)
    report.seconds = {"matching_and_reading_in_parallel": overlapped, **report.seconds}

    name = data_dir.parent.name if data_dir.name == "INPUT" else data_dir.name
    out = PROJECT_ROOT / "outputs" / "contract_review" / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "contract_review_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    (out / "contract_review_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(json.dumps({"stats": result.stats, "report": report.model_dump(), "output": str(out)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
