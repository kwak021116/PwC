"""Run Stages 1-4 and prepare per-Case inputs for the Agent03/04 API."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT, load_settings
from .handoff import load_stage12
from .integration_handoff import build_review_packages, write_handoffs
from .stage3 import make_pending_requests, run_stage3
from .stage4 import run_stage4
from .screening import merge_identical_transaction_cases


def _jsonable(value: Any) -> Any:
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return value


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_jsonable(value), ensure_ascii=False, indent=2), encoding="utf-8")


def run_integrated(
    *,
    source: str = "snapshot",
    pick: int | None = None,
    seed: int | None = None,
    data_dir: str | None = None,
    run_dir: Path | None = None,
    verbose: bool = False,
    on_progress: Callable[[str, str], None] | None = None,
) -> Path:
    settings = load_settings()
    stage12 = load_stage12(data_dir, source=source, pick=pick, seed=seed)  # type: ignore[arg-type]
    # Stage 1/2 snapshots predate the duplicate-case consolidation rule. Apply
    # the same deterministic merge on load so cached/snapshot and live runs agree.
    stage12.result.cases = merge_identical_transaction_cases(stage12.result.cases)
    stage12.result.stats["cases"] = len(stage12.result.cases)
    stage12.result.stats["counterparties_with_cases"] = len({
        (case.ledger, case.counterparty_code) for case in stage12.result.cases
    })
    if run_dir is None:
        run_dir = PROJECT_ROOT / "outputs" / "runs" / f"{datetime.now():%Y%m%d-%H%M%S}-integrated"
    elif not run_dir.is_absolute():
        run_dir = PROJECT_ROOT / run_dir
    run_dir.mkdir(parents=True, exist_ok=False)

    _write(run_dir / "01_normalized.json", stage12.data)
    _write(run_dir / "02_screening_result.json", stage12.result)
    _write(
        run_dir / "stage12_source.json",
        {"source": stage12.source, "stale": stage12.stale, "manifest": stage12.manifest},
    )
    if on_progress:
        on_progress("stages_1_2_complete", f"1·2단계 결과 준비 완료 ({stage12.source})")

    data_path = Path(data_dir) if data_dir else PROJECT_ROOT / settings["data_dir"]
    if not data_path.is_absolute():
        data_path = PROJECT_ROOT / data_path
    data_path = data_path.resolve()

    if on_progress:
        on_progress("stage_3", "3단계 Evidence Review 실행 중")
    catalog, evidence_results, evidence_stats = run_stage3(
        stage12.result, data_path, settings["llm"], verbose=verbose
    )
    _write(run_dir / "03_document_catalog.json", catalog)
    _write(run_dir / "03_evidence_results.json", evidence_results)
    pending = [item for item in evidence_results if item.workflow_status == "Pending"]
    _write(run_dir / "03_pending_results.json", pending)
    _write(run_dir / "03_pending_requests.json", make_pending_requests(evidence_results))
    _write(run_dir / "03_run_log.json", {"run_dir": str(run_dir), "stage": "evidence_review", **evidence_stats})

    if on_progress:
        on_progress("stage_4", "4단계 Code 계산 및 검산 실행 중")
    calculation_results, calculation_stats = run_stage4(stage12.result, evidence_results, stage12.data)
    _write(run_dir / "04_calculation_results.json", calculation_results)
    _write(run_dir / "04_run_log.json", {"run_dir": str(run_dir), "stage": "calculation", **calculation_stats})

    packages = build_review_packages(stage12.result, evidence_results, calculation_results, run_dir.name)
    paths = write_handoffs(packages, run_dir / "handoffs")
    if on_progress:
        on_progress("handoff_ready", f"3·4단계 완료, Agent03/04 입력 {len(paths)}건 준비")
    _write(
        run_dir / "integration_manifest.json",
        {
            "run_id": run_dir.name,
            "stage12_source": stage12.source,
            "stage12_stale": stage12.stale,
            "stage3_cases": len(evidence_results),
            "stage4_cases": len(calculation_results),
            "agent34_handoffs": len(paths),
            "frontend_bridge": "Atech_backend_handoff_v0.1/Atech_backend_handoff/frontend/agent-review-bridge.js",
            "agent34_api": "http://127.0.0.1:8000/api/v1/agent-reviews",
            "agent34_llm_not_called": True,
        },
    )
    print(
        f"[통합 준비 완료] {run_dir} · 1/2 입력={stage12.source} · "
        f"3단계 Ready {evidence_stats['ready']} / Pending {evidence_stats['pending']} / Failed {evidence_stats['failed']} · "
        f"4단계 Completed {calculation_stats['completed']} / Skipped {calculation_stats['skipped']} / "
        f"Failed {calculation_stats['failed']} · Agent03/04 handoff {len(paths)}건"
    )
    print("Agent03/04 입력 handoff를 생성했습니다.")
    return run_dir


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="To-Be 1~4 실행 후 Agent03/04 프론트 handoff 생성")
    parser.add_argument("--source", choices=["snapshot", "cache", "run"], default="snapshot")
    parser.add_argument("--pick", type=int, help="재현할 Stage 1/2 스냅샷 번호")
    parser.add_argument("--seed", type=int, help="스냅샷 선택 재현 시드")
    parser.add_argument("--data-dir", help="원장 및 PDF 폴더")
    parser.add_argument("--run-dir", type=Path, help="결과 폴더; 기본값은 새 timestamp 폴더")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    run_integrated(
        source=args.source,
        pick=args.pick,
        seed=args.seed,
        data_dir=args.data_dir,
        run_dir=args.run_dir,
        verbose=args.verbose,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
