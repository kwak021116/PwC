"""To-Be 3 Evidence Review: 1·2단계 저장 결과를 받아 증빙 검토와 Pending을 만든다."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, load_settings
from .document_reader import build_catalog, link_documents
from .evidence_review import ReviewRunner, review_case_group
from .evidence_schema import DocumentRecord, EvidenceReviewResult, PendingRequestDraft
from .handoff import Stage12, load_stage12
from .schema import Case, ScreeningResult


def _warnings(case: Case) -> list[str]:
    return ["2단계 AI 판정이 검산을 통과하지 못한 Case", *case.failure_reasons] if case.judgment_failed else []


def make_pending_without_documents(case: Case) -> EvidenceReviewResult:
    missing = list(dict.fromkeys(item.strip() for item in case.docs_to_check if item.strip())) or ["관련 계약·증빙"]
    return EvidenceReviewResult(
        case_id=case.case_id,
        counterparty_code=case.counterparty_code,
        counterparty_name=case.counterparty_name,
        perspective=case.perspective,
        processing_status="Completed",
        review_type="evidence_only",
        evidence_status="Insufficient",
        workflow_status="Pending",
        risk="Not Assessed",
        missing_items=missing,
        request_reason="검토 목적에 필요한 관련 계약·증빙을 찾지 못했습니다.",
        warnings=_warnings(case),
    )


def _failed(case: Case, documents: list[DocumentRecord], reason: str) -> EvidenceReviewResult:
    return EvidenceReviewResult(
        case_id=case.case_id,
        counterparty_code=case.counterparty_code,
        counterparty_name=case.counterparty_name,
        perspective=case.perspective,
        processing_status="Failed",
        linked_documents=[item.document_id for item in documents],
        warnings=_warnings(case),
        failure_reason=reason,
    )


def make_pending_requests(results: list[EvidenceReviewResult]) -> list[PendingRequestDraft]:
    return [PendingRequestDraft.from_result(item) for item in results if item.workflow_status == "Pending"]


def run_stage3(
    screening: ScreeningResult,
    data_dir: Path,
    llm_cfg: dict[str, Any],
    verbose: bool = False,
    reviewer: ReviewRunner | None = None,
) -> tuple[list[DocumentRecord], list[EvidenceReviewResult], dict[str, Any]]:
    started = time.perf_counter()
    catalog = build_catalog(data_dir)
    groups: dict[str, list[Case]] = {}
    for case in screening.cases:
        groups.setdefault(case.counterparty_code, []).append(case)

    results_by_case: dict[str, EvidenceReviewResult] = {}
    usage: dict[str, int] = {}
    for cases in groups.values():
        documents = link_documents(cases[0].counterparty_name, catalog)
        if not documents:
            results_by_case.update((case.case_id, make_pending_without_documents(case)) for case in cases)
            continue
        if any(document.read_error for document in documents):
            reason = "관련 PDF 읽기 실패: " + " / ".join(item.file_name for item in documents if item.read_error)
            results_by_case.update((case.case_id, _failed(case, documents, reason)) for case in cases)
            continue
        try:
            reviewed, group_usage = review_case_group(
                cases, documents, screening.closing_date, llm_cfg, verbose, reviewer
            )
        except Exception as exc:  # noqa: BLE001
            reviewed, group_usage = (
                [_failed(case, documents, f"Evidence Review 처리 실패: {exc}") for case in cases],
                {},
            )
        for key, value in group_usage.items():
            usage[key] = usage.get(key, 0) + value
        results_by_case.update((item.case_id, item) for item in reviewed)

    results = [results_by_case[case.case_id] for case in screening.cases]
    return (
        catalog,
        results,
        {
            "total_cases": len(results),
            "ready": sum(item.workflow_status == "ReadyForCalculation" for item in results),
            "pending": sum(item.workflow_status == "Pending" for item in results),
            "failed": sum(item.processing_status == "Failed" for item in results),
            "documents": len(catalog),
            "llm_usage": usage,
            "seconds": round(time.perf_counter() - started, 2),
        },
    )


def _write(path: Path, value: Any) -> None:
    if isinstance(value, list):
        value = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in value]
    elif hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _prepare_run_dir(stage12: Stage12, requested: str | None) -> Path:
    if requested:
        target = Path(requested)
        run_dir = target if target.is_absolute() else PROJECT_ROOT / target
    else:
        run_dir = PROJECT_ROOT / "outputs" / "runs" / f"{datetime.now():%Y%m%d-%H%M%S}-stage34"
    run_dir.mkdir(parents=True, exist_ok=False)
    _write(run_dir / "01_normalized.json", stage12.data)
    _write(run_dir / "02_screening_result.json", stage12.result)
    _write(
        run_dir / "stage12_source.json",
        {"source": stage12.source, "stale": stage12.stale, "manifest": stage12.manifest},
    )
    return run_dir


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = load_settings()
    parser = argparse.ArgumentParser(description="A테크 결산검토 To-Be 3 Evidence Review")
    parser.add_argument("--source", choices=["snapshot", "cache", "run"], default="snapshot", help="1·2단계 결과 출처")
    parser.add_argument("--pick", type=int, help="재현할 스냅샷 번호")
    parser.add_argument("--seed", type=int, help="스냅샷 선택 시드")
    parser.add_argument("--data-dir", help="원장 및 PDF가 있는 폴더")
    parser.add_argument("--run-dir", help="새 3·4단계 결과 폴더")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    stage12 = load_stage12(args.data_dir, source=args.source, pick=args.pick, seed=args.seed)
    run_dir = _prepare_run_dir(stage12, args.run_dir)
    data_dir = (PROJECT_ROOT / (args.data_dir or settings["data_dir"])).resolve()
    catalog, results, stats = run_stage3(stage12.result, data_dir, settings["llm"], args.verbose)
    pending = [item for item in results if item.workflow_status == "Pending"]
    _write(run_dir / "03_document_catalog.json", catalog)
    _write(run_dir / "03_evidence_results.json", results)
    _write(run_dir / "03_pending_results.json", pending)
    _write(run_dir / "03_pending_requests.json", make_pending_requests(results))
    _write(run_dir / "03_run_log.json", {"run_dir": str(run_dir), "stage": "evidence_review", **stats})
    print(
        f"[3] Evidence Review 완료: 전체 {stats['total_cases']}건 · 계산 준비 {stats['ready']}건 · Pending {stats['pending']}건 · 실패 {stats['failed']}건"
    )
    print(f"결과: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
