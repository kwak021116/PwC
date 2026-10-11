"""Existing frontend's decisions, evidence previews, requests and versioned re-evaluation."""

import hashlib
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Header, Query
from pydantic import BaseModel, Field

from backend.routers.review import ReviewError, get_case, page, require, uid
from backend.services import analysis, store
from backend.services import result_adapter as adapter

router = APIRouter(prefix="/api/v1", tags=["case-actions"])


class VersionInput(BaseModel):
    expected_case_version: int = Field(ge=1)


class DecisionInput(VersionInput):
    decision: Literal["Approved", "Rejected"]
    memo: str = Field(default="", max_length=2000)
    return_stage: Literal["Evidence", "Calculation", "Accounting"] | None = None


class ReevaluateInput(VersionInput):
    added_file_ids: list[str] = Field(min_length=1)


class RequestInput(VersionInput):
    run_id: str
    case_id: str
    required_items: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=4000)


class SentInput(BaseModel):
    sent_at: datetime
    note: str = Field(default="", max_length=4000)


def validate_version(run_id, case_id, version, action):
    c = get_case(run_id, case_id)
    if c["case_version"] != version:
        error = ReviewError(409, "CASE_VERSION_CONFLICT", "최신 결과를 확인하세요.")
        error.details = {"latest_version": c["case_version"]}
        raise error
    if action not in c["allowed_actions"] or c["processing_state"] == "Reprocessing":
        raise ReviewError(409, "INVALID_STATE", "현재 결과에서는 이 작업을 수행할 수 없습니다.")
    return c


def idempotent(key, route, body):
    signature = hashlib.sha256((route + body.model_dump_json()).encode()).hexdigest()
    previous = store.get("mutation", key)
    if previous and previous["signature"] != signature:
        raise ReviewError(409, "IDEMPOTENCY_CONFLICT", "동일 키의 요청 내용이 다릅니다.")
    return signature, previous["response"] if previous else None


def update_case(run, dto):
    cases = require("cases", run["run_id"])
    cases = [dto if c["case_id"] == dto["case_id"] else c for c in cases]
    store.put("cases", run["run_id"], cases)
    store.put("case_version", f"{run['run_id']}:{dto['case_id']}:{dto['case_version']}", dto)


@router.post("/runs/{run_id}/cases/{case_id}/decisions")
def decide(run_id: str, case_id: str, body: DecisionInput, key: str = Header(..., alias="Idempotency-Key")):
    from changhoon_review.repository import record_decision

    with store.LOCK:
        signature, prior = idempotent(key, f"decision:{run_id}:{case_id}", body)
        if prior:
            return prior
        c = validate_version(
            run_id, case_id, body.expected_case_version, "Approve" if body.decision == "Approved" else "Reject"
        )
        if body.decision == "Rejected" and not body.memo.strip():
            raise ReviewError(400, "INVALID_INPUT", "반려 사유를 입력하세요.")
        if body.decision == "Rejected" and (not analysis.configured() or not analysis.ready()):
            raise ReviewError(503, "ANALYSIS_NOT_CONFIGURED", "서버 분석 환경과 API 키를 확인하세요.")
        run = require("run", run_id)
        state, result = record_decision(
            run["backend_run_id"], case_id, body.expected_case_version, body.decision, body.memo
        )
        if state != "recorded":
            raise ReviewError(409, "INVALID_STATE", "현재 결과에 결정할 수 없습니다. 최신 결과를 확인하세요.")
        dto = adapter.case_dto(
            require("package", f"{run_id}:{case_id}"),
            result.model_dump(mode="json"),
            run,
            require("dataset", run["dataset_id"])["files"],
        )
        dto["version_history"] = c["version_history"]
        dto["version_history"][-1]["human_decision"] = body.decision
        update_case(run, dto)
        analysis.log(run_id, f"{case_id} · 회계사 {'승인' if body.decision == 'Approved' else '반려'} 기록")
        response = dto
        if body.decision == "Rejected":
            from backend.services.reevaluation import start

            if not analysis.configured() or not analysis.ready():
                raise ReviewError(503, "ANALYSIS_NOT_CONFIGURED", "서버 분석 환경과 API 키를 확인하세요.")
            response = start(run, dto, [], body.return_stage or "Accounting")
        store.put("mutation", key, {"signature": signature, "response": response})
        return response


@router.post("/requests", status_code=201)
def create_request(body: RequestInput):
    with store.LOCK:
        c = validate_version(body.run_id, body.case_id, body.expected_case_version, "CreateRequest")
        request = {
            "request_id": uid("request"),
            "dataset_id": require("run", body.run_id)["dataset_id"],
            "run_id": body.run_id,
            "case_id": body.case_id,
            "case_version": c["case_version"],
            "required_items": body.required_items,
            "reason": body.reason,
            "status": "Draft",
            "created_at": analysis.now(),
            "sent_at": None,
            "note": None,
        }
        analysis.log(body.run_id, f"{body.case_id} · 추가자료 요청 초안 저장")
        return store.put("request", request["request_id"], request)


@router.get("/requests")
def list_requests(
    dataset_id: str | None = None, number: int = Query(1, alias="page", ge=1), page_size: int = Query(20, ge=1, le=100)
):
    return page(
        [r for r in store.all_records("request") if not dataset_id or r["dataset_id"] == dataset_id], number, page_size
    )


@router.post("/requests/{request_id}/sent-record")
def record_sent(request_id: str, body: SentInput):
    with store.LOCK:
        request = require("request", request_id)
        request.update(status="Sent", sent_at=body.sent_at.isoformat(), note=body.note)
        analysis.log(request["run_id"], f"{request['case_id']} · 외부 발송 사실 기록")
        return store.put("request", request_id, request)


@router.get("/files/{file_id}/pages/{page_number}")
def preview(file_id: str, page_number: int):
    file = require("file", file_id)
    if file["kind"] != "PDF" or page_number < 1:
        raise ReviewError(400, "INVALID_INPUT", "PDF 페이지를 선택하세요.")
    from pypdf import PdfReader

    try:
        pages = PdfReader(file["path"]).pages
        if page_number > len(pages):
            raise ReviewError(404, "NOT_FOUND", "페이지가 없습니다.")
        return {"file_id": file_id, "page_number": page_number, "text": pages[page_number - 1].extract_text() or ""}
    except ReviewError:
        raise
    except Exception:
        raise ReviewError(422, "FILE_PARSE_ERROR", "PDF 원문을 읽을 수 없습니다.") from None


@router.post("/runs/{run_id}/cases/{case_id}/reevaluations", status_code=202)
def reevaluate(run_id: str, case_id: str, body: ReevaluateInput, key: str = Header(..., alias="Idempotency-Key")):
    from backend.services.reevaluation import start

    with store.LOCK:
        signature, prior = idempotent(key, f"reevaluate:{run_id}:{case_id}", body)
        if prior:
            return require("job", prior["job_id"])
        c = validate_version(run_id, case_id, body.expected_case_version, "AddEvidence")
        if not analysis.configured() or not analysis.ready():
            raise ReviewError(503, "ANALYSIS_NOT_CONFIGURED", "서버 분석 환경과 API 키를 확인하세요.")
        run = require("run", run_id)
        for fid in body.added_file_ids:
            if require("file", fid)["dataset_id"] != run["dataset_id"]:
                raise ReviewError(400, "INVALID_INPUT", "같은 자료 묶음의 파일을 선택하세요.")
        job = start(run, c, body.added_file_ids)
        store.put("mutation", key, {"signature": signature, "response": job})
        return job


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    from backend.services.reevaluation import refresh

    return refresh(require("job", job_id))
