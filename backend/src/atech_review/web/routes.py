"""`/api/v1` — 기존 프론트 계약 (요청 경로·DTO·오류 형식)을 그대로 따른다."""

from __future__ import annotations

import hashlib
import json
import os
import unicodedata
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import PROJECT_ROOT, load_settings
from . import adapter, runs, store

router = APIRouter(prefix="/api/v1")
MAX_BYTES = 50 * 1024 * 1024
LEDGER_EXT, DOC_EXT = (".xlsx", ".csv"), (".pdf",)


class ReviewError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        self.status, self.code, self.message, self.details = status, code, message, details or {}


def require(kind: str, key: str) -> dict:
    value = store.get(kind, key)
    if value is None:
        raise ReviewError(404, "NOT_FOUND", "자료 또는 실행을 찾을 수 없습니다.")
    return value


def uid(prefix: str) -> str:
    return f"{prefix}-{os.urandom(8).hex()}"


def page(items: list, number: int, size: int) -> dict:
    return {"items": items[(number - 1) * size: number * size], "total": len(items), "page": number,
            "page_size": size}


def configured() -> bool:
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return bool(os.environ.get("OPENAI_API_KEY"))


# ── 자료 ──────────────────────────────────────────────────────────────
class DatasetInput(BaseModel):
    client_name: str = Field(min_length=1, max_length=200)
    closing_date: date


class DatasetUpdate(BaseModel):
    archived: bool


class ManifestInput(BaseModel):
    closing_date: date


def _check_closing_date(value: str) -> None:
    if str(load_settings()["closing_date"]) != value:
        raise ReviewError(400, "INVALID_CLOSING_DATE",
                          f"현재 분석 설정의 결산일({load_settings()['closing_date']})과 같아야 합니다.")


@router.get("/settings")
def settings():
    """화면 기본값 (새 프로젝트의 결산일)."""
    return {"closing_date": str(load_settings()["closing_date"])}


@router.post("/datasets", status_code=201)
def create_dataset(body: DatasetInput):
    _check_closing_date(body.closing_date.isoformat())
    dataset = {"dataset_id": uid("dataset"), "client_name": body.client_name,
               "closing_date": body.closing_date.isoformat(), "created_at": runs.now(), "files": [],
               "excluded_files": [], "errors": [], "ledger_counts": {"sales": 0, "expenses": 0},
               "financial_summary": [], "monthly_sales": []}
    return store.put("dataset", dataset["dataset_id"], dataset)


@router.get("/datasets")
def list_datasets(page_number: int = Query(1, alias="page", ge=1), page_size: int = Query(20, ge=1, le=100)):
    """프로젝트 목록: 자료 묶음마다 최근 회차 요약. 마지막 작업이 최근인 순."""
    all_runs = _newest_first(store.all_records("run"))
    items = []
    for d in store.all_records("dataset"):
        mine = [r for r in all_runs if r["dataset_id"] == d["dataset_id"]]
        latest = mine[0] if mine else None
        times = [d.get("created_at") or ""] + [r.get("finished_at") or r.get("started_at") or "" for r in mine]
        items.append({"dataset_id": d["dataset_id"], "client_name": d["client_name"],
                      "closing_date": d["closing_date"], "created_at": d.get("created_at"),
                      "archived": bool(d.get("archived")),
                      "file_count": len(d["files"]), "run_count": len(mine),
                      "latest_run": public(latest) if latest else None, "updated_at": max(times) or None})
    items.sort(key=lambda x: x["updated_at"] or "", reverse=True)
    return page(items, page_number, page_size)


def pending_files(dataset: dict) -> list[dict]:
    reviewed = set()
    for run in store.all_records("run"):
        if run["dataset_id"] == dataset["dataset_id"] and run["status"] == "Completed":
            manifest = store.get("manifest", run["manifest_id"]) or {"files": []}
            reviewed |= {f["file_id"] for f in manifest["files"]}
    return [f for f in dataset["files"] if f["file_id"] not in reviewed]


@router.patch("/datasets/{dataset_id}")
def update_dataset(dataset_id: str, body: DatasetUpdate):
    """보관함 ↔ 업무함 이동. 실행·결과는 건드리지 않는다."""
    with store.LOCK:
        dataset = require("dataset", dataset_id)
        dataset["archived"] = body.archived
        store.put("dataset", dataset_id, dataset)
    return {**dataset, "pending_files": pending_files(dataset)}


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str):
    dataset = require("dataset", dataset_id)
    return {**dataset, "pending_files": pending_files(dataset)}


def _check_file(name: str, relative: str, data: bytes) -> tuple[str, str] | None:
    """→ (코드, 메시지) 오류 또는 None."""
    parts = PurePosixPath(relative).parts
    if not name or name != Path(name).name or relative.startswith("/") or ".." in parts:
        return "INVALID_INPUT", "파일 경로를 확인하세요."
    if not name.lower().endswith(LEDGER_EXT + DOC_EXT):
        return "UNSUPPORTED_FILE_TYPE", "PDF·XLSX·CSV만 지원합니다."
    if not data or len(data) > MAX_BYTES:
        return "INVALID_FILE_SIZE", "파일은 0바이트 초과, 50MB 이하여야 합니다."
    magic = {".pdf": b"%PDF", ".xlsx": b"PK"}.get(Path(name).suffix.lower())
    if magic and not data.startswith(magic):
        return "INVALID_FILE", "확장자와 파일 형식이 일치하지 않습니다."
    return None


@router.post("/datasets/{dataset_id}/files")
async def upload(dataset_id: str, files: Annotated[list[UploadFile], File()],
                 relative_paths: Annotated[str, Form()] = "[]"):
    require("dataset", dataset_id)
    try:
        paths = json.loads(relative_paths)
        if not isinstance(paths, list) or len(paths) != len(files) or not all(isinstance(p, str) for p in paths):
            raise ValueError
    except ValueError:
        raise ReviewError(400, "INVALID_INPUT",
                          "relative_paths는 파일 순서와 일치하는 문자열 배열이어야 합니다.") from None
    report: dict[str, list] = {"accepted": [], "excluded": [], "errors": []}
    for up, relative in zip(files, paths, strict=True):
        # 폴더 선택 업로드는 브라우저가 filename에 "폴더/하위/파일" 경로를 넣어 보낸다 → 파일 이름만 쓴다.
        name = unicodedata.normalize("NFC", PurePosixPath((up.filename or "").replace("\\", "/")).name)
        relative = unicodedata.normalize("NFC", relative.replace("\\", "/"))
        parts = PurePosixPath(relative).parts
        if any(p.startswith(".") for p in parts) or name.startswith("~$"):  # 숨김·임시 파일
            report["excluded"].append({"name": name, "reason": "실행 입력 제외 자료"})
            continue
        data = await up.read(MAX_BYTES + 1)
        await up.close()
        if problem := _check_file(name, relative, data):
            report["errors"].append({"name": name, "code": problem[0], "message": problem[1]})
            continue
        with store.LOCK:
            dataset = require("dataset", dataset_id)
            if any(f["name"] == name for f in dataset["files"]):
                report["errors"].append({"name": name, "code": "DUPLICATE_FILE", "message":
                                         "같은 이름의 자료가 이미 등록되어 있습니다. 새 자료 묶음으로 실행하세요."})
                continue
            fid = uid("file")
            path = store.root() / "files" / fid
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            is_pdf = name.lower().endswith(DOC_EXT)
            item = {"file_id": fid, "name": name, "relative_path": relative, "kind": "PDF" if is_pdf else "XLSX",
                    "category": "Document" if is_pdf else "Ledger", "parse_status": "Completed",
                    "page_count": _page_count(path) if is_pdf else None,
                    "content_url": f"/api/v1/files/{fid}/content", "sha256": hashlib.sha256(data).hexdigest(),
                    "error": None}
            store.put("file", fid, {**item, "path": str(path), "dataset_id": dataset_id})
            dataset["files"].append(item)
            store.put("dataset", dataset_id, dataset)
            report["accepted"].append(item)
    return report


def _page_count(path: Path) -> int | None:
    from pypdf import PdfReader

    try:
        return len(PdfReader(path).pages)
    except Exception:  # noqa: BLE001 — 쪽 수는 보조 정보
        return None


@router.post("/datasets/{dataset_id}/manifests", status_code=201)
def create_manifest(dataset_id: str, body: ManifestInput):
    with store.LOCK:
        dataset = require("dataset", dataset_id)
        files = pending_files(dataset)
        if not files:
            raise ReviewError(409, "INVALID_STATE", "먼저 자료를 등록하세요.")
        if dataset["closing_date"] != body.closing_date.isoformat():
            raise ReviewError(400, "INVALID_INPUT", "자료 묶음의 결산일과 일치해야 합니다.")
        manifest = {"manifest_id": uid("manifest"), "dataset_id": dataset_id, "closing_date": dataset["closing_date"],
                    "files": [{"file_id": f["file_id"], "sha256": f["sha256"]} for f in files], "excluded_files": [],
                    "created_at": runs.now()}
        return store.put("manifest", manifest["manifest_id"], manifest)


@router.get("/datasets/{dataset_id}/ledgers")
def ledgers(dataset_id: str, type: str, page_number: int = Query(1, alias="page", ge=1),
            page_size: int = Query(50, ge=1, le=100)):
    dataset = require("dataset", dataset_id)
    if type not in ("sales", "expenses"):
        raise ReviewError(400, "INVALID_INPUT", "원장 종류를 확인하세요.")
    run = next((r for r in store.all_records("run") if r["dataset_id"] == dataset_id and r["status"] == "Completed"),
               None)
    saved = (store.get("ledgers", run["run_id"]) or []) if run else []
    rows = [adapter.transaction(t, dataset["files"]) for t in saved]
    return page([r for r in rows if r["ledger_type"] == type], page_number, page_size)


@router.get("/files/{file_id}/content")
def content(file_id: str):
    item = require("file", file_id)
    if not Path(item["path"]).is_file():
        raise ReviewError(404, "FILE_NOT_FOUND", "서버에 원본 자료가 없습니다.")
    pdf = item["kind"] == "PDF"
    return FileResponse(item["path"], filename=item["name"],
                        media_type="application/pdf" if pdf else "application/octet-stream",
                        content_disposition_type="inline" if pdf else "attachment")


@router.get("/files/{file_id}/pages/{page_number}")
def preview(file_id: str, page_number: int):
    from ..document_reader import read_pdf

    item = require("file", file_id)
    if item["kind"] != "PDF" or page_number < 1:
        raise ReviewError(400, "INVALID_INPUT", "PDF 페이지를 선택하세요.")
    try:
        pages = {p.page: p.text for p in read_pdf(Path(item["path"])).pages}
    except Exception:  # noqa: BLE001
        raise ReviewError(422, "FILE_PARSE_ERROR", "PDF 원문을 읽을 수 없습니다.") from None
    if page_number not in pages:
        raise ReviewError(404, "NOT_FOUND", "페이지가 없습니다.")
    return {"file_id": file_id, "page_number": page_number, "text": pages[page_number]}


# ── 실행 ──────────────────────────────────────────────────────────────
class RunInput(BaseModel):
    manifest_id: str
    opinion: bool | None = None  # 의견 생성(3·4번) 포함 여부. 없으면 기본 (ATECH_WEB_OPINION, 기본 포함)


def _newest_first(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda r: r.get("started_at") or "", reverse=True)


def public(run: dict) -> dict:
    return {k: v for k, v in run.items() if k not in ("data_dir", "out_dir")}


@router.get("/runs")
def list_runs(dataset_id: str | None = None, page_number: int = Query(1, alias="page", ge=1),
              page_size: int = Query(20, ge=1, le=100)):
    items = [public(r) for r in _newest_first(store.all_records("run"))
             if not dataset_id or r["dataset_id"] == dataset_id]
    return page(items, page_number, page_size)


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    return public(require("run", run_id))


@router.post("/runs", status_code=202)
def start_run(body: RunInput, idempotency_key: str = Header(..., alias="Idempotency-Key")):
    with store.LOCK:
        receipt = store.get("receipt", idempotency_key)
        if receipt:
            if receipt["manifest_id"] != body.manifest_id:
                raise ReviewError(409, "IDEMPOTENCY_CONFLICT", "동일 키로 다른 실행을 요청할 수 없습니다.")
            return public(require("run", receipt["run_id"]))
        manifest = require("manifest", body.manifest_id)
        dataset = require("dataset", manifest["dataset_id"])
        if {f["file_id"] for f in manifest["files"]} - {f["file_id"] for f in pending_files(dataset)}:
            raise ReviewError(409, "ALREADY_REVIEWED", "이미 검토한 자료입니다. 새 결산자료를 업로드하세요.")
        _check_closing_date(manifest["closing_date"])
        names = [require("file", f["file_id"])["name"] for f in manifest["files"]]
        if not any(n.lower().endswith(LEDGER_EXT) for n in names):
            raise ReviewError(400, "MISSING_REQUIRED_FILES", "원장(Excel·CSV)을 하나 이상 등록하세요.")
        if not configured():
            raise ReviewError(503, "ANALYSIS_NOT_CONFIGURED", "서버 .env에 OPENAI_API_KEY를 설정하세요.")
        if any(r["status"] == "Running" or r.get("graph_state") == "Saving" for r in store.all_records("run")):
            raise ReviewError(409, "RUN_BUSY", "다른 분석이 진행 중입니다. 끝난 뒤 실행하세요.")
        opinion = body.opinion if body.opinion is not None else os.environ.get("ATECH_WEB_OPINION", "1") != "0"
        run = store.put("run", (r := runs.new_run(dataset, manifest, opinion))["run_id"], r)
        store.put("receipt", idempotency_key, {"manifest_id": body.manifest_id, "run_id": run["run_id"]})
    runs.start(run)
    return public(require("run", run["run_id"]))


@router.post("/runs/{run_id}/retry", status_code=202)
def retry(run_id: str):
    require("run", run_id)
    raise ReviewError(409, "INVALID_STATE", "재시도는 지원하지 않습니다. 같은 자료로 새 자료 묶음을 만들어 실행하세요.")


@router.get("/runs/{run_id}/activity")
def activity(run_id: str, page_number: int = Query(1, alias="page", ge=1), page_size: int = Query(50, ge=1, le=100)):
    require("run", run_id)
    return page(store.get("activity", run_id) or [], page_number, page_size)


@router.get("/runs/{run_id}/export")
def export(run_id: str):
    require("run", run_id)
    raise ReviewError(501, "NOT_IMPLEMENTED", "내보내기는 아직 지원하지 않습니다. 실행 결과 폴더의 JSON을 확인하세요.")


# ── Case ──────────────────────────────────────────────────────────────
def _cases(run_id: str) -> list[dict]:
    if require("run", run_id)["status"] != "Completed":
        raise ReviewError(409, "INVALID_STATE", "검토 결과가 아직 준비되지 않았습니다.")
    return store.get("cases", run_id) or []


@router.get("/runs/{run_id}/cases")
def list_cases(run_id: str, status: str | None = None, q: str = "",
               page_number: int = Query(1, alias="page", ge=1), page_size: int = Query(20, ge=1, le=100)):
    items = [c for c in _cases(run_id) if (not status or c["status"] == status)
             and q.lower() in f"{c['customer_name']} {c['case_id']} {c['issue']}".lower()]
    return page(items, page_number, page_size)


@router.get("/runs/{run_id}/cases/{case_id}")
def get_case(run_id: str, case_id: str, version: int | None = None):
    item = next((c for c in _cases(run_id) if c["case_id"] == case_id), None)
    if item is None or (version is not None and version != item["case_version"]):
        raise ReviewError(404, "NOT_FOUND", "해당 Case 또는 버전이 없습니다.")
    return item


class VersionInput(BaseModel):
    expected_case_version: int = Field(ge=1)


class DecisionInput(VersionInput):
    decision: Literal["Approved", "Rejected"]
    memo: str = Field(default="", max_length=2000)
    return_stage: Literal["Evidence", "Calculation", "Accounting"] | None = None


def _allowed(run_id: str, case_id: str, version: int, action: str) -> dict:
    c = get_case(run_id, case_id)
    if c["case_version"] != version:
        raise ReviewError(409, "CASE_VERSION_CONFLICT", "최신 결과를 확인하세요.",
                          {"latest_version": c["case_version"]})
    if action not in c["allowed_actions"]:
        raise ReviewError(409, "INVALID_STATE", "현재 결과에서는 이 작업을 수행할 수 없습니다.")
    return c


def _idempotent(key: str, route: str, body: BaseModel) -> tuple[str, dict | None]:
    signature = hashlib.sha256((route + body.model_dump_json()).encode()).hexdigest()
    prior = store.get("mutation", key)
    if prior and prior["signature"] != signature:
        raise ReviewError(409, "IDEMPOTENCY_CONFLICT", "동일 키의 요청 내용이 다릅니다.")
    return signature, prior["response"] if prior else None


@router.post("/runs/{run_id}/cases/{case_id}/decisions")
def decide(run_id: str, case_id: str, body: DecisionInput, key: str = Header(..., alias="Idempotency-Key")):
    """결정을 사람 검토 목록에 기록한다. 반려도 재실행하지 않고 결정으로만 남긴다 (재검토는 아직 없음).
    목록의 모든 항목에 결정이 모이면 그래프가 재개되어 저장까지 간다."""
    with store.LOCK:
        signature, prior = _idempotent(key, f"decision:{run_id}:{case_id}", body)
        if prior:
            return prior
        _allowed(run_id, case_id, body.expected_case_version, "Approve" if body.decision == "Approved" else "Reject")
        if body.decision == "Rejected" and not body.memo.strip():
            raise ReviewError(400, "INVALID_INPUT", "반려 사유를 입력하세요.")
        runs.decide(run_id, case_id, body.decision, body.memo)
        response = get_case(run_id, case_id)
        if body.decision == "Rejected":  # 프론트는 반려 응답을 작업(job)으로 추적한다: 바로 끝난 작업으로 돌려준다
            job_id = uid("job")
            response = store.put("job", job_id, {"job_id": job_id, "run_id": run_id, "case_id": case_id,
                                                 "status": "Completed", "created_at": runs.now(),
                                                 "finished_at": runs.now(), "error": None,
                                                 "message": "반려를 기록했습니다."})
        store.put("mutation", key, {"signature": signature, "response": response})
        return response


@router.post("/runs/{run_id}/cases/{case_id}/reevaluations", status_code=202)
def reevaluate(run_id: str, case_id: str):
    raise ReviewError(409, "NOT_SUPPORTED", "Case 재검토는 아직 지원하지 않습니다.")


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    return require("job", job_id)


# ── 자료요청 초안 ─────────────────────────────────────────────────────
class RequestInput(VersionInput):
    run_id: str
    case_id: str
    required_items: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=4000)


class SentInput(BaseModel):
    sent_at: datetime
    note: str = Field(default="", max_length=4000)


@router.post("/requests", status_code=201)
def create_request(body: RequestInput):
    with store.LOCK:
        c = _allowed(body.run_id, body.case_id, body.expected_case_version, "CreateRequest")
        request = {"request_id": uid("request"), "dataset_id": require("run", body.run_id)["dataset_id"],
                   "run_id": body.run_id, "case_id": body.case_id, "case_version": c["case_version"],
                   "required_items": body.required_items, "reason": body.reason, "status": "Draft",
                   "created_at": runs.now(), "sent_at": None, "note": None}
        runs.log(body.run_id, f"{body.case_id} · 추가자료 요청 초안 저장")
        return store.put("request", request["request_id"], request)


@router.get("/requests")
def list_requests(dataset_id: str | None = None, number: int = Query(1, alias="page", ge=1),
                  page_size: int = Query(20, ge=1, le=100)):
    items = [r for r in store.all_records("request") if not dataset_id or r["dataset_id"] == dataset_id]
    return page(items, number, page_size)


@router.post("/requests/{request_id}/sent-record")
def record_sent(request_id: str, body: SentInput):
    with store.LOCK:
        request = require("request", request_id)
        request.update(status="Sent", sent_at=body.sent_at.isoformat(), note=body.note)
        runs.log(request["run_id"], f"{request['case_id']} · 외부 발송 사실 기록")
        return store.put("request", request_id, request)
