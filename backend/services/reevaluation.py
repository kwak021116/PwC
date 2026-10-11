"""Re-run stages 3–6 for one existing Case; preserve the original selection and versions."""

import json
import os
import shutil
import subprocess
import sys

from . import analysis, store
from . import result_adapter as adapter

_PROCESSES = {}


def start(run, case, added_ids, return_stage="Evidence"):
    job = {
        "job_id": "job-" + os.urandom(16).hex(),
        "run_id": run["run_id"],
        "case_id": case["case_id"],
        "case_version": case["case_version"] + 1,
        "status": "Running",
        "error": None,
        "created_at": analysis.now(),
        "finished_at": None,
    }
    work = store.storage_root() / "jobs" / job["job_id"]
    work.mkdir(parents=True)
    previous_inputs = store.get("case_inputs", f"{run['run_id']}:{case['case_id']}")
    shutil.copytree(previous_inputs or analysis.directory(run) / "inputs", work / "inputs")
    for fid in added_ids:
        file = store.get("file", fid)
        shutil.copy2(file["path"], work / "inputs" / file["name"])
    data = {
        "case_id": case["case_id"],
        "case_version": job["case_version"],
        "backend_run_id": run["backend_run_id"],
        "result_dir": str(analysis.directory(run) / "result"),
        "return_stage": return_stage,
        "package": store.get("package", f"{run['run_id']}:{case['case_id']}"),
        "evidence_native": store.get("stage3", f"{run['run_id']}:{case['case_id']}"),
    }
    (work / "input.json").write_text(json.dumps(data), encoding="utf-8")
    environment = dict(os.environ)
    environment.update(
        OTEL_SDK_DISABLED="true",
        CREWAI_TRACING_ENABLED="false",
        CREWAI_STORAGE_DIR=str(work / "crew-storage"),
        ATECH_SOURCE_DIR=str(work / "inputs"),
        ATECH_RUN_SOURCE_DIR=str(work / "inputs"),
    )
    with (work / "worker.log").open("w") as log:
        worker = subprocess.Popen(
            [sys.executable, "-m", "backend.workers.case_review", str(work)],
            cwd=analysis.ROOT,
            env=environment,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    _PROCESSES[job["job_id"]] = worker
    job["worker_pid"] = worker.pid
    case["processing_state"] = "Reprocessing"
    from backend.routers.case_actions import update_case

    update_case(run, case)
    analysis.log(run["run_id"], f"{case['case_id']} · 추가자료 검토 시작")
    return store.put("job", job["job_id"], job)


def refresh(job):
    with store.LOCK:
        job = store.get("job", job["job_id"]) or job
        if job["status"] != "Running":
            return {k: v for k, v in job.items() if k != "worker_pid"}
        work = store.storage_root() / "jobs" / job["job_id"]
        try:
            output = adapter.read_json(work / "result.json")
        except (OSError, ValueError):
            output = None
        child = _PROCESSES.get(job["job_id"])
        try:
            os.kill(job["worker_pid"], 0)
            running = child.poll() is None if child else True
        except (ProcessLookupError, PermissionError):
            running = False
        if output is None and running:
            return {k: v for k, v in job.items() if k != "worker_pid"}
        run = store.get("run", job["run_id"])
        cases = store.get("cases", job["run_id"])
        previous = next(c for c in cases if c["case_id"] == job["case_id"])
        from backend.routers.case_actions import update_case

        if output and output["status"] == "Completed":
            from changhoon_review.models import AgentReviewResponse
            from changhoon_review.repository import get_review, save_review

            result = AgentReviewResponse.model_validate(output["result"])
            saved = get_review(result.run_id, result.case_id)
            if saved is None or saved.case_version < result.case_version:
                save_review(result)
            analysis.refresh_files(store.get("dataset", run["dataset_id"]))
            dto = adapter.case_dto(
                output["package"], output["result"], run, store.get("dataset", run["dataset_id"])["files"]
            )
            dto["version_history"] = previous["version_history"] + dto["version_history"]
            dto["version_history"][-1]["created_at"] = analysis.now()
            update_case(run, dto)
            store.put("package", f"{run['run_id']}:{job['case_id']}", output["package"])
            if output.get("evidence_native"):
                store.put("stage3", f"{run['run_id']}:{job['case_id']}", output["evidence_native"])
            store.put("case_inputs", f"{run['run_id']}:{job['case_id']}", str(work / "inputs"))
            job.update(status="Completed", finished_at=analysis.now())
            for key, status in [("review", "Review"), ("pending", "Pending"), ("closed", "Closed")]:
                run["counts"][key] = sum(c["status"] == status for c in store.get("cases", run["run_id"]))
            store.put("run", run["run_id"], run)
        else:
            previous["processing_state"] = "Rework"
            update_case(run, previous)
            job.update(
                status="Failed",
                finished_at=analysis.now(),
                error={
                    "code": "REEVALUATION_FAILED",
                    "message": "자료 재검토에 실패했습니다. 이전 결과를 유지합니다. 실행 로그를 확인하세요.",
                },
            )
        analysis.log(run["run_id"], f"{job['case_id']} · 재검토 {job['status']}")
        store.put("job", job["job_id"], job)
        return {k: v for k, v in job.items() if k != "worker_pid"}
