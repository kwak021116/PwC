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
    client_name: str = Field(min_length=1, max_length=60)  # 화면 입력칸도 60자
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


# 실행마다 run_id로 저장한 기록 (결과·결정·회계사 메모·플래그·자료 대기·이력)
RUN_KINDS = ("run", "cases", "ledgers", "decisions", "activity", "case_waiting", "case_flags", "case_reviews")


@router.delete("/datasets/{dataset_id}", status_code=204)
def delete_dataset(dataset_id: str):
    """프로젝트 삭제: 자료 묶음과 그 회차·결과·결정·요청·업로드 원본·체크포인트를 모두 지운다 (되돌릴 수 없음).
    실행 중이거나 저장 중인 회차가 있으면 거절한다."""
    import shutil

    with store.LOCK:
        dataset = require("dataset", dataset_id)
        mine = [r for r in store.all_records("run") if r["dataset_id"] == dataset_id]
        if any(r["status"] == "Running" or r.get("graph_state") == "Saving" for r in mine):
            raise ReviewError(409, "INVALID_STATE", "실행 중인 회차가 있어 삭제할 수 없습니다. 끝난 뒤에 지우세요.")
        for r in mine:
            for kind in RUN_KINDS:
                store.delete(kind, r["run_id"])
            shutil.rmtree(store.root() / "runs" / r["run_id"], ignore_errors=True)
            try:
                runs.graph().checkpointer.delete_thread(r["run_id"])
            except Exception:  # noqa: BLE001 — 체크포인트가 없으면 지울 것도 없다
                pass
        for m in store.all_records("manifest"):
            if m["dataset_id"] == dataset_id:
                store.delete("manifest", m["manifest_id"])
        for q in store.all_records("request"):
            if q["dataset_id"] == dataset_id:
                store.delete("request", q["request_id"])
        for f in dataset["files"]:
            store.delete("file", f["file_id"])
            (store.root() / "files" / f["file_id"]).unlink(missing_ok=True)
        store.delete("dataset", dataset_id)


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


@router.get("/runs/{run_id}/monthly")
def monthly(run_id: str):
    """요약의 월별 거래 막대: 그 실행 원장을 달별로 합친다 (Case 표시는 화면이 Case 거래로 센다)."""
    require("run", run_id)
    months: dict[str, dict] = {}
    for t in store.get("ledgers", run_id) or []:
        row = adapter.transaction(t, [])
        m = months.setdefault(str(row["date"])[:7], {"sales_krw": 0, "sales_count": 0,
                                                     "expenses_krw": 0, "expenses_count": 0})
        m[f"{row['ledger_type']}_krw"] += row["amount_krw"]
        m[f"{row['ledger_type']}_count"] += 1
    return {"items": [{"month": k, **v} for k, v in sorted(months.items())]}


@router.get("/runs/{run_id}/customers")
def customers(run_id: str):
    """요약의 거래처 집중도: 그 실행 원장을 매출·비용 거래처별로 합친다 (금액 큰 순)."""
    require("run", run_id)
    groups: dict[tuple, dict] = {}
    for t in store.get("ledgers", run_id) or []:
        row = adapter.transaction(t, [])
        key = (row["ledger_type"], row["customer_code"] or row["customer_name"])
        g = groups.setdefault(key, {"ledger_type": row["ledger_type"], "customer_code": row["customer_code"],
                                    "customer_name": row["customer_name"], "amount_krw": 0, "count": 0})
        g["amount_krw"] += row["amount_krw"]
        g["count"] += 1
    return {"items": sorted(groups.values(), key=lambda g: -g["amount_krw"])}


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
def _stage(c: dict, waiting: dict) -> str:
    """회계사 쪽 단계 (AI 값과 따로): 결정했으면 완료, 자료 요청을 보냈으면 자료 대기, 아니면 할 일."""
    if c["human_decision"] in ("Approved", "Rejected", "NotRequired"):
        return "Done"
    return "Waiting" if waiting.get(c["case_id"]) else "Todo"


def _cases(run_id: str) -> list[dict]:
    """Case 목록. 회계사가 단 플래그와 자료 대기는 결과와 따로 저장해 두고 읽을 때 붙인다."""
    if require("run", run_id)["status"] != "Completed":
        raise ReviewError(409, "INVALID_STATE", "검토 결과가 아직 준비되지 않았습니다.")
    flags = store.get("case_flags", run_id) or {}
    waiting = store.get("case_waiting", run_id) or {}
    reviews = store.get("case_reviews", run_id) or {}
    return [{**c, "flag": flags.get(c["case_id"]), "stage": _stage(c, waiting),
             "reason": adapter.review_reason(c),
             "issue": "정상 종결" if adapter.normal_closed(c) else adapter.issue_label(c["case_id"], c["issue"], c.get("bundle")),
             **_reviewer(c, reviews.get(c["case_id"]))}
            for c in store.get("cases", run_id) or []]


def _reviewer(c: dict, saved: dict | None) -> dict:
    """회계사 메모·조정 금액. AI 검토의견·조정 후보는 고정이고, 회계사 값은 따로 붙인다.
    조정 금액은 저장한 적 없으면 AI 조정 후보."""
    return {"reviewer_memo": saved["memo"] if saved else "",
            "reviewer_adjustment_krw": saved["adjustment_amount_krw"] if saved else c["adjustment_amount_krw"]}


def _set_waiting(run_id: str, case_id: str, on: bool) -> None:
    with store.LOCK:
        waiting = store.get("case_waiting", run_id) or {}
        if on:
            waiting[case_id] = True
        else:
            waiting.pop(case_id, None)
        store.put("case_waiting", run_id, waiting)


RANK = {"risk": {"High": 3, "Medium": 2, "Low": 1}, "evidence": {"Sufficient": 2, "Insufficient": 1},
        "stage": {"Todo": 0, "Waiting": 1, "Done": 2},
        "human_decision": {"Awaiting": 0, "Approved": 1, "Rejected": 2, "NotRequired": 3},
        "reason": {r: len(adapter.REASONS) - i for i, r in enumerate(adapter.REASONS)}}
SORT_KEYS = {"customer": lambda c: c["customer_name"] or "", "amount": lambda c: c["transaction_amount_krw"] or 0,
             "risk": lambda c: RANK["risk"].get(c["risk"], 0),
             "evidence": lambda c: RANK["evidence"].get(c["evidence"], 0),
             "stage": lambda c: RANK["stage"][c["stage"]],
             "decision": lambda c: RANK["human_decision"].get(c["human_decision"], 0),
             "reason": lambda c: RANK["reason"][c["reason"]],  # 처음 누르면 조정 후보부터 (내림차순)
             "progress": lambda c: (RANK["stage"][c["stage"]],
                                    RANK["human_decision"].get(c["human_decision"], 0))}


@router.get("/runs/{run_id}/cases")
def list_cases(run_id: str, status: str | None = None, stage: str | None = None, q: str = "",
               sort: str | None = None, desc: bool = False,
               page_number: int = Query(1, alias="page", ge=1), page_size: int = Query(20, ge=1, le=100)):
    # 단계 "Normal" = 정상 종결만. 완료(Done)에는 정상 종결을 넣지 않는다 (회계사가 결정한 것만)
    normal = lambda c: c["reason"] == "Normal"  # noqa: E731
    items = [c for c in _cases(run_id) if (not status or c["status"] == status)
             and (not stage or (normal(c) if stage == "Normal" else c["stage"] == stage and not normal(c)))
             and q.lower() in f"{c['customer_name']} {c['case_id']} {c['issue']}".lower()]
    if sort in SORT_KEYS:  # 쪽을 나누기 전에 정렬한다 (같은 값은 원래 순서)
        items.sort(key=SORT_KEYS[sort], reverse=desc)
    return page(items, page_number, page_size)


class ReviewInput(BaseModel):
    memo: str = Field(default="", max_length=2000)  # 결정 메모와 같은 한도: 검토 완료 때 결정 메모로 넘김
    adjustment_amount_krw: int | None = None


@router.put("/runs/{run_id}/cases/{case_id}/review")
def save_review(run_id: str, case_id: str, body: ReviewInput):
    """회계사 메모·조정 금액 저장 (검토 완료 전까지). 완료한 건은 고칠 수 없다."""
    with store.LOCK:
        if get_case(run_id, case_id)["stage"] == "Done":
            raise ReviewError(409, "INVALID_STATE", "검토를 완료한 건은 고칠 수 없습니다.")
        reviews = store.get("case_reviews", run_id) or {}
        reviews[case_id] = {"memo": body.memo, "adjustment_amount_krw": body.adjustment_amount_krw,
                            "saved_at": runs.now()}
        store.put("case_reviews", run_id, reviews)
    return get_case(run_id, case_id)


@router.post("/runs/{run_id}/cases/{case_id}/received")
def received(run_id: str, case_id: str):
    """요청한 자료를 받음: 자료 대기 → 미결. 그 Case로 보낸 요청은 받음으로. 마감 전 자료 대기 Case만."""
    if require("run", run_id).get("graph_state") != "WaitingHuman" or get_case(run_id, case_id)["stage"] != "Waiting":
        raise ReviewError(409, "INVALID_STATE", "자료 대기 중인 건만 받음으로 바꿀 수 있습니다.")
    _set_waiting(run_id, case_id, False)
    with store.LOCK:
        for r in store.all_records("request"):
            if r["run_id"] == run_id and r["case_id"] == case_id and r["status"] == "Sent":
                store.put("request", r["request_id"], {**r, "status": "Received", "received_at": runs.now()})
    runs.log(run_id, f"{case_id} · 추가자료 받음")
    return get_case(run_id, case_id)


class FlagInput(BaseModel):
    flag: Literal["red", "yellow", "green", "gray"] | None = None


@router.put("/runs/{run_id}/cases/{case_id}/flag")
def set_flag(run_id: str, case_id: str, body: FlagInput):
    """작업 표시용 색 플래그. 검토 결과·버전은 건드리지 않는다. null이면 뗀다."""
    with store.LOCK:
        get_case(run_id, case_id)
        flags = store.get("case_flags", run_id) or {}
        if body.flag:
            flags[case_id] = body.flag
        else:
            flags.pop(case_id, None)
        store.put("case_flags", run_id, flags)
    return {"case_id": case_id, "flag": body.flag}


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
    """결정을 사람 검토 목록에 기록한다. 반려도 결정으로만 남긴다 (재검토 없음).
    그래프 재개(결과 저장)는 회계사가 검토를 마감할 때 (POST /runs/{id}/close)."""
    with store.LOCK:
        signature, prior = _idempotent(key, f"decision:{run_id}:{case_id}", body)
        if prior:
            return prior
        _allowed(run_id, case_id, body.expected_case_version, "Approve" if body.decision == "Approved" else "Reject")
        if body.decision == "Rejected" and not body.memo.strip():
            raise ReviewError(400, "INVALID_INPUT", "반려 사유를 입력하세요.")
        runs.decide(run_id, case_id, body.decision, body.memo)
        response = get_case(run_id, case_id)
        store.put("mutation", key, {"signature": signature, "response": response})
        return response


@router.post("/runs/{run_id}/close")
def close_run(run_id: str):
    """검토 마감: 남은 검토(미결 · 자료 대기)가 없을 때만. 이때 그래프를 재개해 결과를 저장한다."""
    with store.LOCK:
        run = require("run", run_id)
        if run["status"] != "Completed" or run.get("graph_state") != "WaitingHuman":
            raise ReviewError(409, "INVALID_STATE", "마감할 수 있는 검토가 아닙니다.")
        left = sum(c["stage"] != "Done" for c in _cases(run_id))
        if left:
            raise ReviewError(409, "INVALID_STATE", f"남은 검토가 {left}건 있습니다.", {"remaining": left})
        closed = runs.close(run_id)
        if not closed:
            raise ReviewError(409, "INVALID_STATE", "결정이 빠진 항목이 있습니다.")
        runs.log(run_id, "검토 마감")
        return closed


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
    # waiting: 보냈고 자료를 아직 못 받은 요청 (사이드바 숫자)
    return {**page(items, number, page_size), "waiting": sum(r["status"] == "Sent" for r in items)}


@router.post("/requests/{request_id}/sent-record")
def record_sent(request_id: str, body: SentInput):
    with store.LOCK:
        request = require("request", request_id)
        request.update(status="Sent", sent_at=body.sent_at.isoformat(), note=body.note)
        _set_waiting(request["run_id"], request["case_id"], True)  # 보냈으면 거래처 차례: 자료 대기
        runs.log(request["run_id"], f"{request['case_id']} · 외부 발송 사실 기록")
        return store.put("request", request_id, request)
