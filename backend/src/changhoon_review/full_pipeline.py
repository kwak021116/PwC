"""In-process coordinator for the complete To-Be 1~6 review workflow."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

ROOT = Path(__file__).resolve().parents[3]
_LOCK = threading.RLock()
_JOBS: dict[str, dict] = {}
_ACTIVE_JOB_ID: str | None = None


def _case_error_message(error: Exception) -> str:
    """Return a safe, actionable summary without exposing provider text or secrets."""
    error_name = type(error).__name__
    if error_name == "RateLimitError":
        return "LLM API 사용 한도 또는 크레딧 문제로 검토하지 못했습니다. API 제공자 사용량·결제 상태를 확인하세요."
    if error_name == "ValueError":
        return "Agent 결과 형식 또는 입력 검증에 실패했습니다. 실행 폴더의 상세 로그를 확인하세요."
    return "Case 처리 중 오류가 발생했습니다. 실행 폴더의 상세 로그를 확인하세요."


def _safe_error_detail(error: Exception) -> str:
    """Keep useful exception context while redacting common credential formats."""
    detail = str(error).strip() or "예외 메시지가 제공되지 않았습니다."
    detail = re.sub(
        r"(?i)(api[_-]?key|authorization|bearer|token)(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2[REDACTED]",
        detail,
    )
    detail = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[REDACTED_API_KEY]", detail)
    return detail[:4000] + ("… (상세 내용 일부 생략)" if len(detail) > 4000 else "")


class FullRunRequest(BaseModel):
    source: Literal["run", "snapshot", "cache"] = "run"
    pick: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def snapshot_pick_only(self) -> FullRunRequest:
        if self.pick is not None and self.source != "snapshot":
            raise ValueError("pick은 source=snapshot일 때만 지정할 수 있습니다.")
        return self


def start_full_run(request: FullRunRequest) -> dict:
    global _ACTIVE_JOB_ID
    with _LOCK:
        if _ACTIVE_JOB_ID is not None:
            current = _JOBS.get(_ACTIVE_JOB_ID, {})
            if current.get("status") in {"Queued", "Running"}:
                raise RuntimeError("전체 파이프라인 실행이 이미 진행 중입니다.")

        job_id = uuid4().hex
        _ACTIVE_JOB_ID = job_id
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "Queued",
            "stage": "queued",
            "message": "전체 1~6단계 실행을 대기 중입니다.",
            "source": request.source,
            "pick": request.pick,
            "run_id": None,
            "run_dir": None,
            "completed_cases": 0,
            "total_cases": 0,
            "current_case": None,
            "results": [],
            "pipeline_summary": None,
            "error": None,
        }
        worker = threading.Thread(
            target=_run_full_pipeline,
            args=(job_id, request),
            name=f"full-review-{job_id[:8]}",
            daemon=True,
        )
        worker.start()
        return dict(_JOBS[job_id])


def get_full_run(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return json.loads(json.dumps(job, ensure_ascii=False)) if job else None


def _update(job_id: str, **values) -> None:
    with _LOCK:
        _JOBS[job_id].update(values)


def _run_full_pipeline(
    job_id: str,
    request: FullRunRequest,
    *,
    data_dir: Path | None = None,
    output_dir: Path | None = None,
) -> None:
    global _ACTIVE_JOB_ID
    run_dir: Path | None = None
    try:
        load_dotenv(ROOT / ".env", override=True)
        run_id = f"{datetime.now():%Y%m%d-%H%M%S}-web-{job_id[:8]}"
        run_dir = output_dir or ROOT / "outputs" / "runs" / run_id
        stage_message = (
            "1·2단계 원본 자료 정규화와 Screening 실행 중" if request.source == "run" else "1·2단계 결과를 불러오는 중"
        )
        _update(
            job_id,
            status="Running",
            stage="stages_1_4",
            message=stage_message,
            run_id=run_id,
            run_dir=str(run_dir),
            results=[],
            completed_cases=0,
            total_cases=0,
        )

        from atech_review.integrated_run import run_integrated

        run_integrated(
            source=request.source,
            pick=request.pick,
            data_dir=str(data_dir) if data_dir is not None else None,
            run_dir=run_dir,
            on_progress=lambda stage, message: _update(job_id, stage=stage, message=message),
        )

        pipeline_summary = {}
        for filename, key in (("03_run_log.json", "evidence_review"), ("04_run_log.json", "calculation")):
            try:
                stage_log = json.loads((run_dir / filename).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            fields = ("total_cases", "ready", "pending", "failed", "completed", "skipped")
            pipeline_summary[key] = {field: stage_log[field] for field in fields if field in stage_log}
        _update(job_id, pipeline_summary=pipeline_summary)

        handoff_dir = run_dir / "handoffs"
        package_paths = sorted(handoff_dir.glob("SCR-*.json"))
        screening = json.loads((run_dir / "02_screening_result.json").read_text(encoding="utf-8"))
        upstream_results = {
            filename: {
                item["case_id"]: item
                for item in json.loads((run_dir / filename).read_text(encoding="utf-8"))
            }
            for filename in ("03_evidence_results.json", "04_calculation_results.json")
        }
        if len(package_paths) != len(screening["cases"]):
            raise RuntimeError("선정 Case와 handoff 파일 수가 일치하지 않습니다.")

        _update(
            job_id,
            stage="agents_5_6",
            message="5~6단계 실행 중: Case별 회계 의견 작성과 통제 검토",
            total_cases=len(package_paths),
        )

        from changhoon_review.crew import run_review_package
        from changhoon_review.models import ReviewPackage
        from changhoon_review.repository import save_review

        result_dir = run_dir / "agent_reviews"
        result_dir.mkdir(parents=True, exist_ok=True)
        results: list[dict] = []
        failures = 0
        for index, package_path in enumerate(package_paths, start=1):
            case_id = package_path.stem
            case_name = None
            case_perspective = None
            case_amount = None
            _update(
                job_id,
                current_case=case_id,
                message=f"5~6단계 실행 중: {case_id} ({index}/{len(package_paths)})",
            )
            try:
                for filename, native_results in upstream_results.items():
                    upstream = native_results.get(case_id, {})
                    if upstream.get("processing_status") == "Failed":
                        raise ValueError(
                            f"{filename}: upstream processing failed: "
                            f"{upstream.get('failure_reason') or '검증 실패'}"
                        )
                package = ReviewPackage.model_validate_json(package_path.read_text(encoding="utf-8"))
                package.run_id = run_id
                package_path.write_text(package.model_dump_json(indent=2), encoding="utf-8")
                case_name = package.case.counterparty_name
                case_perspective = package.case.perspective
                case_amount = package.case.total_amount
                result = run_review_package(package)
                save_review(result)
                output_path = result_dir / f"{case_id}.json"
                summary = {
                    "case_id": result.case_id,
                    "counterparty_name": case_name,
                    "perspective": case_perspective,
                    "selection_reason": package.case.selection_reason,
                    "screening_findings": [dict(finding) for finding in package.case.findings],
                    "amount": case_amount,
                    "risk": result.accounting_review.risk,
                    "evidence": result.accounting_review.evidence,
                    "status": result.accounting_review.status,
                    "control": result.control_review.disposition,
                    "processing_state": result.processing_state,
                    "error": None,
                    "error_message": None,
                    "error_detail": None,
                    "control_reasons": result.control_review.rework_requests,
                    "control_checks": [check.model_dump(mode="json") for check in result.control_review.checks],
                    "control_summary": result.control_review.accountant_handoff_summary,
                    "issue": result.accounting_review.issue,
                    "opinion": result.accounting_review.opinion,
                    "action": result.accounting_review.action,
                    "basis_references": [
                        reference.model_dump(mode="json") for reference in result.accounting_review.basis_references
                    ],
                    "finding_assessments": [
                        finding.model_dump(mode="json") for finding in result.accounting_review.finding_assessments
                    ],
                    "remaining_accounting_questions": result.accounting_review.remaining_accounting_questions,
                    "uncertainties": result.accounting_review.uncertainties,
                    "evidence_status": package.evidence_review.status,
                    "evidence_review_type": package.evidence_review.review_type,
                    "evidence_requirements": [
                        requirement.model_dump(mode="json") for requirement in package.evidence_review.requirements
                    ],
                    "missing_items": package.evidence_review.missing_items,
                    "evidence_notes": package.evidence_review.notes,
                    "evidence_references": [
                        reference.model_dump(mode="json") for reference in package.evidence_review.references
                    ],
                    "calculations": [
                        calculation.model_dump(mode="json") for calculation in package.calculation.results
                    ],
                    "result_path": str(output_path),
                }
                output_path.write_text(
                    json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception as error:
                failures += 1
                summary = {
                    "case_id": case_id,
                    "counterparty_name": case_name,
                    "perspective": case_perspective,
                    "amount": case_amount,
                    "risk": None,
                    "evidence": None,
                    "status": "Failed",
                    "control": "NotRun",
                    "processing_state": "Failed",
                    "error": type(error).__name__,
                    "error_message": _case_error_message(error),
                    "error_detail": _safe_error_detail(error),
                    "error_path": str(result_dir / f"{case_id}.error.json"),
                }
                (result_dir / f"{case_id}.error.json").write_text(
                    json.dumps(
                        {
                            "case_id": case_id,
                            "error_type": type(error).__name__,
                            "error_message": summary["error_message"],
                            "error_detail": summary["error_detail"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

            results.append(summary)
            _update(job_id, completed_cases=index, results=list(results))

        final_status = "CompletedWithFailures" if failures else "Completed"
        _update(
            job_id,
            status=final_status,
            stage="completed",
            current_case=None,
            message=(f"전체 1~6단계 완료: Agent03/04 성공 {len(package_paths) - failures}건, 실패 {failures}건"),
        )
    except Exception as error:
        _update(
            job_id,
            status="Failed",
            failed_stage=_JOBS[job_id].get("stage"),
            stage="failed",
            current_case=None,
            message="전체 파이프라인이 중단됐습니다. 실행 폴더의 run 로그를 확인하세요.",
            error=type(error).__name__,
        )
    finally:
        with _LOCK:
            if _ACTIVE_JOB_ID == job_id:
                _ACTIVE_JOB_ID = None
