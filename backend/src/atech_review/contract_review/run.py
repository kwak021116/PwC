"""2번 계약·증빙 검토 실행 진입점 (LangGraph 노드와 CLI가 함께 쓴다)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from llm_runtime import ask_json, reset_budget

from ..config import PROJECT_ROOT, load_settings, load_yaml
from ..contract_review_schema import BundleReview, ContractReviewResult, DataRequest, Finding
from ..matching.documents import Ask
from ..matching_schema import MatchingResult
from ..schema import Transaction
from .checks import (
    ReviewUnit,
    check_accuracy,
    check_consideration,
    check_cutoff,
    check_occurrence,
    contract_amount,
    judgment_targets,
    recognition_terms,
)
from .judge import judge_unit, valuation_facts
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
    return units


def run_contract_review(
    txns: list[Transaction], matching: MatchingResult, data_dir: Path, closing: date, *,
    ask: Ask = ask_json, cache_dir: Path | None = CACHE_DIR,
) -> tuple[ContractReviewResult, ContractReviewReport]:
    cfg = load_yaml("contract_review.yaml")
    units = build_units(txns, matching)
    names = {f for u in units for f in u.documents} | {d.file_name for d in matching.common_documents}
    t0 = time.perf_counter()
    readings, pages, usd = read_documents(data_dir, names, ask, cache_dir)
    t1 = time.perf_counter()
    common_terms = [t for d in matching.common_documents if d.file_name in readings
                    for t in readings[d.file_name].terms]

    plans = []
    for u in units:
        # 증빙으로 분류된 문서라도 계약 조건이 적혀 있으면(약정서 등) 그 조건을 쓴다
        terms = [t for f in u.documents if f in readings for t in readings[f].terms]
        recognition = recognition_terms(terms, [])
        tol = cfg["amount_tolerance"]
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
        plans.append((u, usable, code, targets, bool(valuation_facts(u, readings))))

    def judge(plan: tuple) -> tuple[list[Finding], str | None, float]:
        u, usable, code, targets, valuation = plan
        if not targets and not valuation:
            return [], None, 0.0
        context = usable + [c for c in common_terms if c not in usable]  # 회계정책은 모든 판단의 근거로 함께 준다
        return judge_unit(u, targets, context, readings, code, cfg, ask, closing, valuation=valuation,
                          pages=pages)

    t2 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        judged = list(pool.map(judge, plans))
    t3 = time.perf_counter()

    reviews = []
    for (u, usable, code, *_), (agent, human, cost) in zip(plans, judged, strict=True):
        usd += cost
        # 기간귀속은 모든 거래에 판정이 있어야 한다. Code도 에이전트도 정하지 못한 거래는 자료 부족으로 남긴다
        decided = {i for f in code + agent if f.assertion == "cutoff" for i in f.txn_ids}
        left = [t.txn_id for t in u.txns if t.txn_id not in decided]
        if left:
            agent = agent + [Finding(assertion="cutoff", status="insufficient", txn_ids=left, decided_by="code",
                                     summary="인식 시점을 정할 조건·증빙이 부족해 기간귀속을 판정하지 못함",
                                     missing_item="이 거래에 적용되는 인식 조건(인도조건 등)과 그 충족일 증빙")]
        failed = [f for f in u.documents if f in readings and readings[f].agent_error]
        if failed and not human:
            human = f"문서를 읽지 못함: {', '.join(failed)}"
        reviews.append(BundleReview(
            review_id=u.review_id, contract_no=u.contract_no, counterparty_names=u.counterparty_names,
            txn_ids=[t.txn_id for t in u.txns], documents=u.documents, terms=usable, findings=code + agent,
            needs_human=human,
            warnings=[f"{f}: {w}" for f in u.documents if f in readings for w in readings[f].warnings],
        ))

    requests = [DataRequest(txn_ids=[m.txn_id for m in matching.data_requests], item="계약서·이행 증빙",
                            reason="1번 매칭에서 연결된 문서가 없음")] if matching.data_requests else []
    for r in reviews:  # 같은 검토 단위에서 같은 자료가 필요하면 한 건으로 묶는다
        needed: dict[str, list[Finding]] = defaultdict(list)
        for f in r.findings:
            if f.status == "insufficient":
                needed[f.missing_item or ""].append(f)
        requests += [DataRequest(txn_ids=list(dict.fromkeys(t for f in fs for t in f.txn_ids)), item=item,
                                 reason=f"{r.review_id}: {fs[0].summary}") for item, fs in needed.items()]
    result = ContractReviewResult(reviews=reviews, common_terms=common_terms, data_requests=requests)
    report = ContractReviewReport(
        documents_read=len(readings),
        failed_documents=sorted(n for n, r in readings.items() if r.agent_error),
        units=len(units), empty_contracts=sum(not b.transactions for b in matching.bundles),
        judged_units=sum(1 for p in plans if p[3] or p[4]),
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
