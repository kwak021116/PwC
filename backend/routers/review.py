"""Local HTTP boundary for To-Be 1/2. Later decisions deliberately remain unavailable."""

import hashlib
import json
import unicodedata
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, Header, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.services import analysis, store
from backend.services.result_adapter import transaction
from llm_runtime import load_llm_settings  # backend/src는 analysis 모듈이 sys.path에 넣는다

router = APIRouter(prefix="/api/v1", tags=["review"])


class ReviewError(Exception):
    def __init__(self, status, code, message, retryable=False):
        self.status, self.code, self.message, self.retryable = (
            status,
            code,
            message,
            retryable,
        )


def require(kind, key):
    value = store.get(kind, key)
    if value is None:
        raise ReviewError(404, "NOT_FOUND", "자료 또는 실행을 찾을 수 없습니다.")
    return value


def uid(prefix):
    return prefix + "-" + uuid4().hex


def page(items, number, size):
    return {
        "items": items[(number - 1) * size : number * size],
        "total": len(items),
        "page": number,
        "page_size": size,
    }


class DatasetInput(BaseModel):
    client_name: str = Field(min_length=1, max_length=200)
    closing_date: date


class ManifestInput(BaseModel):
    closing_date: date


class RunInput(BaseModel):
    manifest_id: str


@router.post("/datasets", status_code=201)
def create_dataset(body: DatasetInput):
    dataset = {
        "dataset_id": uid("dataset"),
        "client_name": body.client_name,
        "closing_date": body.closing_date.isoformat(),
        "files": [],
        "excluded_files": [],
        "errors": [],
        "ledger_counts": {"sales": 0, "expenses": 0},
        "financial_summary": [],
        "monthly_sales": [],
    }
    return store.put("dataset", dataset["dataset_id"], dataset)


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str):
    dataset = require("dataset", dataset_id)
    return {**dataset, "pending_files": pending_files(dataset)}


def pending_files(dataset):
    reviewed = set()
    for run in store.all_records("run"):
        if run["dataset_id"] == dataset["dataset_id"] and run["status"] == "Completed":
            manifest = store.get("manifest", run["manifest_id"])
            if manifest:
                reviewed.update(f["file_id"] for f in manifest["files"])
    return [f for f in dataset["files"] if f["file_id"] not in reviewed]


@router.post("/datasets/{dataset_id}/files")
async def upload(
    dataset_id: str, files: Annotated[list[UploadFile], File()], relative_paths: Annotated[str, Form()] = "[]"
):
    require("dataset", dataset_id)
    try:
        paths = json.loads(relative_paths)
        if not isinstance(paths, list) or len(paths) != len(files) or not all(isinstance(p, str) for p in paths):
            raise ValueError()
    except ValueError:
        raise ReviewError(
            400,
            "INVALID_INPUT",
            "relative_paths는 파일 순서와 일치하는 문자열 배열이어야 합니다.",
        ) from None
    report = {"accepted": [], "excluded": [], "errors": []}
    for upload, relative in zip(files, paths, strict=True):
        name = unicodedata.normalize("NFC", upload.filename or "")
        relative = unicodedata.normalize("NFC", relative.replace("\\", "/"))
        parts = PurePosixPath(relative).parts
        if (
            any(p.startswith(".") or p == "_강사용" for p in parts)
            or name.startswith("~$")
            or "ground_truth" in name.lower()
        ):
            report["excluded"].append({"name": name, "reason": "실행 입력 제외 자료"})
            continue
        if not name or name != Path(name).name or "\\" in name or relative.startswith("/") or ".." in parts:
            report["errors"].append(
                {
                    "name": name,
                    "code": "INVALID_INPUT",
                    "message": "파일 경로를 확인하세요.",
                }
            )
            continue
        if not name.lower().endswith((".pdf", ".xlsx")):
            report["errors"].append(
                {
                    "name": name,
                    "code": "UNSUPPORTED_FILE_TYPE",
                    "message": "PDF 또는 XLSX만 지원합니다.",
                }
            )
            continue
        data = await upload.read(50 * 1024 * 1024 + 1)
        if len(data) > 50 * 1024 * 1024 or not data:
            report["errors"].append(
                {
                    "name": name,
                    "code": "INVALID_FILE_SIZE",
                    "message": "파일은 0바이트 초과, 50MB 이하여야 합니다.",
                }
            )
            continue
        if not data.startswith(b"%PDF" if name.lower().endswith(".pdf") else b"PK"):
            report["errors"].append(
                {
                    "name": name,
                    "code": "INVALID_FILE",
                    "message": "확장자와 파일 형식이 일치하지 않습니다.",
                }
            )
            continue
        with store.LOCK:
            dataset = require("dataset", dataset_id)
            if any(f["name"] == name for f in dataset["files"]):
                report["errors"].append(
                    {
                        "name": name,
                        "code": "DUPLICATE_FILE",
                        "message": "같은 이름의 자료가 이미 등록되어 있습니다. 새 자료 묶음으로 실행하세요.",
                    }
                )
                continue
            fid = uid("file")
            directory = store.storage_root() / "files"
            directory.mkdir(exist_ok=True)
            path = directory / fid
            path.write_bytes(data)
            item = {
                "file_id": fid,
                "name": name,
                "relative_path": relative,
                "kind": "PDF" if name.lower().endswith(".pdf") else "XLSX",
                "category": "Ledger"
                if "원장" in name
                else "FinancialSummary"
                if "재무요약" in name
                else "Contract"
                if "계약" in name
                else "Evidence",
                "parse_status": "Queued",
                "page_count": None,
                "content_url": f"/api/v1/files/{fid}/content",
                "sha256": hashlib.sha256(data).hexdigest(),
                "error": None,
            }
            store.put("file", fid, {**item, "path": str(path), "dataset_id": dataset_id})
            dataset["files"].append(item)
            store.put("dataset", dataset_id, dataset)
            report["accepted"].append(item)
        await upload.close()
    return report


@router.post("/datasets/{dataset_id}/manifests", status_code=201)
def create_manifest(dataset_id: str, body: ManifestInput):
    with store.LOCK:
        dataset = require("dataset", dataset_id)
        files = pending_files(dataset)
        if not files:
            raise ReviewError(409, "INVALID_STATE", "먼저 자료를 등록하세요.")
        if dataset["closing_date"] != body.closing_date.isoformat():
            raise ReviewError(400, "INVALID_INPUT", "자료 묶음의 결산일과 일치해야 합니다.")
        manifest = {
            "manifest_id": uid("manifest"),
            "dataset_id": dataset_id,
            "closing_date": dataset["closing_date"],
            "files": [{"file_id": f["file_id"], "sha256": f["sha256"]} for f in files],
            "excluded_files": [],
            "rule_version": "to-be-1-6",
            "prompt_version": "week-4",
            "model": load_llm_settings().model,
            "created_at": analysis.now(),
        }
        return store.put("manifest", manifest["manifest_id"], manifest)


@router.get("/runs")
def list_runs(
    dataset_id: str | None = None,
    page_number: int = Query(1, alias="page", ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return page(
        [analysis.public_run(r) for r in store.all_records("run") if not dataset_id or r["dataset_id"] == dataset_id],
        page_number,
        page_size,
    )


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    return analysis.public_run(require("run", run_id))


def make_run(dataset_id, manifest_id, source_mode):
    return {
        "run_id": uid("run"),
        "dataset_id": dataset_id,
        "manifest_id": manifest_id,
        "source_mode": source_mode,
        "status": "Running",
        "started_at": analysis.now(),
        "finished_at": None,
        "completed_stage": None,
        "steps": analysis.steps(),
        "counts": {},
        "error": None,
        "retryable": False,
    }


@router.post("/runs", status_code=202)
def start_run(
    body: RunInput,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    with store.LOCK:
        receipt = store.get("receipt", idempotency_key)
        if receipt:
            if receipt["manifest_id"] != body.manifest_id:
                raise ReviewError(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "동일 키로 다른 실행을 요청할 수 없습니다.",
                )
            return analysis.public_run(require("run", receipt["run_id"]))
        manifest = require("manifest", body.manifest_id)
        dataset = require("dataset", manifest["dataset_id"])
        pending_ids = {f["file_id"] for f in pending_files(dataset)}
        if any(f["file_id"] not in pending_ids for f in manifest["files"]):
            raise ReviewError(409, "ALREADY_REVIEWED", "이미 검토한 자료입니다. 새 결산자료를 업로드하세요.")
        names = {require("file", f["file_id"])["name"] for f in manifest["files"]}
        required = {
            "2026_매출원장.xlsx",
            "2026_비용원장.xlsx",
            "A테크_2026_재무요약.xlsx",
        }
        from atech_review.config import load_settings

        if str(load_settings()["closing_date"]) != manifest["closing_date"]:
            raise ReviewError(400, "INVALID_CLOSING_DATE", "현재 분석 설정은 2026년 결산만 지원합니다.")
        if required - names:
            raise ReviewError(
                400,
                "MISSING_REQUIRED_FILES",
                "매출원장·비용원장·재무요약 Excel 3개를 원래 이름으로 등록하세요.",
            )
        if not analysis.configured():
            raise ReviewError(
                503,
                "ANALYSIS_NOT_CONFIGURED",
                "서버 .env에 OPENAI_API_KEY를 설정하세요.",
            )
        if not analysis.ready():
            raise ReviewError(
                503,
                "ANALYSIS_RUNTIME_MISSING",
                "현재 가상환경에 pyproject.toml의 백엔드 의존성을 설치하세요.",
            )
        if any(r["dataset_id"] == dataset["dataset_id"] and r["status"] == "Running" for r in store.all_records("run")):
            raise ReviewError(409, "RUN_BUSY", "이 자료 묶음의 분석이 이미 진행 중입니다.")
        run = make_run(dataset["dataset_id"], manifest["manifest_id"], "LiveAnalysis")
        run["steps"][0]["status"] = "Completed"
        run["steps"][1]["status"] = "Running"
        analysis.prepare(run, dataset, manifest)
        store.put("run", run["run_id"], run)
        store.put(
            "receipt",
            idempotency_key,
            {"manifest_id": body.manifest_id, "run_id": run["run_id"]},
        )
        analysis.execute(run["run_id"])
        return analysis.public_run(run)


@router.get("/runs/{run_id}/cases")
def list_cases(
    run_id: str,
    status: str | None = None,
    q: str = "",
    page_number: int = Query(1, alias="page", ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    run = analysis.public_run(require("run", run_id))
    if run["status"] != "Completed":
        raise ReviewError(409, "INVALID_STATE", "검토 결과가 아직 준비되지 않았습니다.")
    items = [
        c
        for c in require("cases", run_id)
        if (not status or c["status"] == status)
        and q.lower() in f"{c['customer_name']} {c['case_id']} {c['issue']}".lower()
    ]
    return page(items, page_number, page_size)


@router.get("/runs/{run_id}/cases/{case_id}")
def get_case(run_id: str, case_id: str, version: int | None = None):
    run = analysis.public_run(require("run", run_id))
    if run["status"] != "Completed":
        raise ReviewError(409, "INVALID_STATE", "검토 결과가 아직 준비되지 않았습니다.")
    item = next((c for c in require("cases", run_id) if c["case_id"] == case_id), None)
    if item is None:
        raise ReviewError(404, "", "해당 Case 또는 버전이 없습니다.")
    if version is not None:
        item = store.get("case_version", f"{run_id}:{case_id}:{version}")
        if item is None:
            raise ReviewError(404, "NOT_FOUND", "해당 버전이 없습니다.")
    return item


@router.get("/datasets/{dataset_id}/ledgers")
def ledgers(
    dataset_id: str,
    type: str,
    page_number: int = Query(1, alias="page", ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    dataset = require("dataset", dataset_id)
    if type not in ["sales", "expenses"]:
        raise ReviewError(400, "INVALID_INPUT", "원장 종류를 확인하세요.")
    run = next(
        (r for r in store.all_records("run") if r["dataset_id"] == dataset_id and r["status"] == "Completed"),
        None,
    )
    rows = require("ledgers", run["run_id"])[type] if run else []
    return page([transaction(t, dataset["files"]) for t in rows], page_number, page_size)


@router.get("/runs/{run_id}/activity")
def activity(
    run_id: str,
    page_number: int = Query(1, alias="page", ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    require("run", run_id)
    return page(store.get("activity", run_id) or [], page_number, page_size)


@router.get("/files/{file_id}/content")
def content(file_id: str):
    item = require("file", file_id)
    if not Path(item["path"]).is_file():
        raise ReviewError(404, "FILE_NOT_FOUND", "서버에 원본 자료가 없습니다.")
    return FileResponse(
        item["path"],
        filename=item["name"],
        media_type="application/pdf"
        if item["kind"] == "PDF"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        content_disposition_type="inline" if item["kind"] == "PDF" else "attachment",
    )


@router.post("/runs/{run_id}/retry", status_code=202)
def retry(
    run_id: str,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
):
    with store.LOCK:
        key = "retry:" + idempotency_key
        prior = store.get("receipt", key)
        if prior:
            if prior["run_id"] != run_id:
                raise ReviewError(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "동일 키로 다른 실행을 재시도할 수 없습니다.",
                )
            return analysis.public_run(require("run", run_id))
        run = require("run", run_id)
        if run["status"] != "Failed" or not run["retryable"]:
            raise ReviewError(409, "INVALID_STATE", "재시도 가능한 실패 실행이 아닙니다.")
        if not analysis.configured() or not analysis.ready():
            raise ReviewError(
                503,
                "ANALYSIS_NOT_CONFIGURED",
                "분석 환경과 서버 API 키를 먼저 설정하세요.",
            )
        if any(r["dataset_id"] == run["dataset_id"] and r["status"] == "Running" for r in store.all_records("run")):
            raise ReviewError(409, "RUN_BUSY", "자료 묶음의 다른 분석이 진행 중입니다.")
        run.update(status="Running", finished_at=None, error=None, retryable=False, counts={}, analysis_errors=[])
        for step in run["steps"]:
            step.update(status="Queued", attempt=step["attempt"] + 1)
        run["steps"][0]["status"] = "Completed"
        run["steps"][1]["status"] = "Running"
        analysis.prepare(run, require("dataset", run["dataset_id"]), require("manifest", run["manifest_id"]))
        store.put("run", run_id, run)
        store.put("receipt", key, {"run_id": run_id})
        analysis.execute(run_id)
        return analysis.public_run(run)
