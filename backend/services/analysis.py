"""Durable UI run boundary around the received Stage 1–6 pipeline."""

import importlib.util
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import result_adapter as adapter
from . import store

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend" / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend" / "src"))
_PROCESSES = {}


def now():
    return datetime.now(UTC).isoformat()


def configured():
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
    return bool(os.environ.get("OPENAI_API_KEY"))


def ready():
    return all(importlib.util.find_spec(m) for m in ("crewai", "pypdf", "pandas", "yaml"))


def steps():
    return [
        {"key": key, "label": label, "role": role, "status": "Queued", "message": "", "attempt": 1}
        for key, label, role in [
            ("Validation", "입력 검증", "Code"),
            ("Normalization", "자료 정규화", "Code"),
            ("Screening", "검토 후보 선정", "AI"),
            ("Evidence", "계약·증빙 검토", "AI"),
            ("Calculation", "조건 비교·금액 계산", "Code"),
            ("Accounting", "회계 검토", "AI"),
            ("Control", "검증", "AI"),
            ("Finalization", "최종 검토 결과", "Workflow"),
        ]
    ]


def directory(run):
    return store.storage_root() / "runs" / run["run_id"] / run["attempt_id"]


def prepare(run, dataset, manifest):
    run["attempt_id"] = os.urandom(8).hex()
    inputs = directory(run) / "inputs"
    inputs.mkdir(parents=True)
    for f in manifest["files"]:
        source = store.get("file", f["file_id"])
        shutil.copy2(source["path"], inputs / source["name"])


def execute(run_id):
    run = store.get("run", run_id)
    work = directory(run)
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
            [sys.executable, "-m", "backend.workers.full_review", str(work)],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    _PROCESSES[run_id] = worker
    run["worker_pid"] = worker.pid
    store.put("run", run_id, run)


def log(run_id, message):
    with store.LOCK:
        items = store.get("activity", run_id) or []
        items.append(
            {
                "activity_id": os.urandom(8).hex(),
                "run_id": run_id,
                "occurred_at": now(),
                "message": message,
                "actor": "server",
            }
        )
        store.put("activity", run_id, items)


def fail(run, message):
    run.update(
        status="Failed",
        finished_at=now(),
        retryable=True,
        error={"code": "ANALYSIS_FAILED", "message": message, "details": {}, "retryable": True},
    )
    step = next((s for s in run["steps"] if s["status"] == "Running"), run["steps"][-1])
    step["status"] = "Failed"
    store.put("run", run["run_id"], run)
    log(run["run_id"], message)


def alive(run):
    child = _PROCESSES.get(run["run_id"])
    if child:
        return child.poll() is None
    try:
        os.kill(run["worker_pid"], 0)
        return True
    except (KeyError, ProcessLookupError, PermissionError):
        return False


def public_run(run):
    with store.LOCK:
        run = store.get("run", run["run_id"]) or run
        if run["status"] == "Running":
            try:
                job = adapter.read_json(directory(run) / "progress.json")
            except (OSError, ValueError):
                job = None
            if job:
                stage = job.get("failed_stage") or job["stage"]
                index = {
                    "queued": 1,
                    "stages_1_4": 1,
                    "stages_1_2_complete": 3,
                    "stage_3": 3,
                    "stage_4": 4,
                    "handoff_ready": 5,
                    "agents_5_6": 5,
                    "completed": 8,
                }.get(stage, 1)
                for i, step in enumerate(run["steps"]):
                    step.update(
                        status="Completed" if i < index else "Running" if i == index else "Queued",
                        message=job.get("message", "") if i == index else "",
                    )
                if job["status"] in ("Completed", "CompletedWithFailures"):
                    try:
                        finish(run, directory(run) / "result", job)
                    except Exception:
                        fail(run, "결과 형식 또는 저장에 실패했습니다. 로컬 실행 로그를 확인하세요.")
                elif job["status"] == "Failed":
                    fail(run, job["message"])
                else:
                    store.put("run", run["run_id"], run)
            if run["status"] == "Running" and not alive(run):
                fail(run, "분석 작업이 중단되었습니다. 실행 로그를 확인하고 재시도하세요.")
    worker = _PROCESSES.get(run["run_id"])
    if worker and worker.poll() is not None:
        _PROCESSES.pop(run["run_id"], None)
    return {k: v for k, v in run.items() if k not in {"worker_pid", "attempt_id"}}


def finish(run, path, job):
    bundle = adapter.read_bundle(path)
    dataset = store.get("dataset", run["dataset_id"])
    run.update(status="Completed", finished_at=now(), completed_stage="Control", retryable=False, error=None)
    refresh_files(dataset)
    files = dataset["files"]
    dataset.update(adapter.dataset_values(bundle, dataset))
    outputs = []
    summaries = {s["case_id"]: s for s in job["results"]}
    for package_path in sorted((path / "handoffs").glob("SCR-*.json")):
        package = adapter.read_json(package_path)
        cid = package["case"]["case_id"]
        summary = summaries[cid]
        result = adapter.read_json(path / "agent_reviews" / f"{cid}.json") if summary["status"] != "Failed" else None
        dto = adapter.case_dto(package, result, run, files, error=summary.get("error_message"))
        store.put("package", f"{run['run_id']}:{cid}", package)
        evidence_native = (
            next(e for e in adapter.read_json(path / "03_evidence_results.json") if e["case_id"] == cid)
            if (path / "03_evidence_results.json").exists()
            else None
        )
        if evidence_native:
            store.put("stage3", f"{run['run_id']}:{cid}", evidence_native)
        store.put("case_version", f"{run['run_id']}:{cid}:1", dto)
        outputs.append(dto)
    run["counts"] = adapter.counts(bundle, outputs)
    run["backend_run_id"] = job["run_id"]
    run["pipeline_summary"] = job.get("pipeline_summary")
    for step in run["steps"]:
        step.update(status="Completed", message="")
    if run["counts"]["failed_cases"]:
        run["steps"][-1]["message"] = f"검토 실패 {run['counts']['failed_cases']}건 · 개별 결과를 확인하세요."
    store.put("dataset", dataset["dataset_id"], dataset)
    store.put("cases", run["run_id"], outputs)
    store.put("ledgers", run["run_id"], {k: bundle[k] for k in ("sales", "expenses")})
    store.put("screening", run["run_id"], bundle["result"])
    store.put("run", run["run_id"], run)
    log(run["run_id"], f"전체 검토 완료 · Case {len(outputs)}건 · 실패 {run['counts']['failed_cases']}건")


def refresh_files(dataset):
    files = dataset["files"]
    for file in files:
        if file["kind"] == "PDF":
            from pypdf import PdfReader

            try:
                file["page_count"] = len(PdfReader(store.get("file", file["file_id"])["path"]).pages)
                file["parse_status"] = "Completed"
            except Exception:
                file["parse_status"] = "Failed"
        else:
            file["parse_status"] = "Completed"
        source = store.get("file", file["file_id"])
        store.put("file", file["file_id"], {**source, **file})
    store.put("dataset", dataset["dataset_id"], dataset)
