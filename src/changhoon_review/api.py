from __future__ import annotations

import logging
import json
import sqlite3
from threading import Lock
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .models import AgentReviewRequest, AgentReviewResponse, ApprovalRequest
from .repository import get_idempotent_result, get_review, record_decision, request_hash, save_review
from .full_pipeline import FullRunRequest, get_full_run, start_full_run

logger = logging.getLogger("changhoon_review.api")
MAX_REQUEST_BYTES = 4 * 1024 * 1024
_IDEMPOTENCY_LOCKS: dict[str, Lock] = {}
_IDEMPOTENCY_LOCKS_GUARD = Lock()

app = FastAPI(
    title="A-Tech Agent03/04 Review API",
    version="0.1.0",
    description="Stage 2 Case + Stage 3 Evidence + Stage 4 Code handoff를 받아 Agent03/04 검토를 실행합니다.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8080", "http://127.0.0.1:8080"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Idempotency-Key"],
)


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "atech-review-full-pipeline"}


@app.post("/api/v1/full-runs", status_code=202)
def start_complete_pipeline(payload: FullRunRequest) -> dict:
    """Start To-Be 1~4 plus Agent03/04 as one background workflow."""
    try:
        return start_full_run(payload)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail={"code": "FULL_RUN_ACTIVE", "message": str(error)}) from None


@app.get("/api/v1/full-runs/{job_id}")
def read_complete_pipeline(job_id: str) -> dict:
    result = get_full_run(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "전체 실행을 찾을 수 없습니다."})
    return result


@app.post("/api/v1/agent-reviews", response_model=AgentReviewResponse)
def agent_review(payload: AgentReviewRequest, request: Request) -> AgentReviewResponse:
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail={"code": "FILE_TOO_LARGE", "message": "검토 입력이 너무 큽니다."})
    idempotency_key = request.headers.get("Idempotency-Key")
    body_hash = None
    if idempotency_key:
        if len(idempotency_key) > 128:
            raise HTTPException(status_code=400, detail={"code": "INVALID_INPUT", "message": "Idempotency-Key가 너무 깁니다."})
        canonical = json.dumps(payload.package.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        body_hash = request_hash(canonical)
        with _IDEMPOTENCY_LOCKS_GUARD:
            lock = _IDEMPOTENCY_LOCKS.setdefault(idempotency_key, Lock())
        with lock:
            outcome, cached = get_idempotent_result(idempotency_key, body_hash)
            if outcome == "hit":
                return get_review(cached.run_id, cached.case_id) or cached
            if outcome == "conflict":
                raise HTTPException(status_code=409, detail={"code": "IDEMPOTENCY_CONFLICT",
                                                            "message": "같은 키로 다른 입력이 전달되었습니다."})
            return _execute_review(payload, idempotency_key, body_hash)
    return _execute_review(payload, None, None)


def _execute_review(payload: AgentReviewRequest, idempotency_key: str | None,
                    body_hash: str | None) -> AgentReviewResponse:
    try:
        project_root = Path(__file__).resolve().parents[2]
        load_dotenv(project_root / ".env", override=True)
        # Load CrewAI only when a review is requested so the UI and health
        # endpoint can start without initializing the LLM runtime.
        from .crew import run_review_package

        package = payload.package
        if not package.run_id:
            package = package.model_copy(update={"run_id": f"agent34-{uuid4().hex[:12]}"})
        result = run_review_package(package)
        save_review(result, idempotency_key, body_hash)
        return result
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail={"code": "CASE_VERSION_CONFLICT", "message": "이미 저장된 run_id·Case·버전입니다. 새 버전을 사용하세요."},
        ) from None
    except (ValueError, RuntimeError) as error:
        # Do not echo provider messages, local paths, document content, or secrets to the browser.
        logger.warning("Agent review rejected for case %s (%s)", payload.package.case.case_id, type(error).__name__)
        raise HTTPException(
            status_code=422,
            detail={"code": "AGENT_REVIEW_FAILED", "message": "검토 실행에 실패했습니다. 입력 형식과 서버 실행 로그를 확인하세요."},
        ) from None
    except Exception as error:  # CrewAI/provider exceptions vary by version.
        logger.error("Agent review failed for case %s (%s)", payload.package.case.case_id, type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail={"code": "LLM_OR_WORKFLOW_ERROR", "message": "Agent 실행 중 오류가 발생했습니다. 원본 결과는 저장되지 않았습니다."},
        ) from None


@app.get("/api/v1/agent-reviews/{run_id}/{case_id}", response_model=AgentReviewResponse)
def read_agent_review(run_id: str, case_id: str) -> AgentReviewResponse:
    result = get_review(run_id, case_id)
    if result is None:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Agent 검토 결과를 찾을 수 없습니다."})
    return result


@app.post("/api/v1/agent-reviews/{run_id}/{case_id}/decisions", response_model=AgentReviewResponse)
def record_approval(run_id: str, case_id: str, decision: ApprovalRequest) -> AgentReviewResponse:
    outcome, value = record_decision(
        run_id, case_id, decision.expected_case_version, decision.decision, decision.memo.strip()
    )
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Agent 검토 결과를 찾을 수 없습니다."})
    if outcome == "version_conflict":
        raise HTTPException(status_code=409, detail={"code": "CASE_VERSION_CONFLICT", "details": value,
                                                    "message": "최신 검토 결과를 다시 확인해 주세요."})
    if outcome == "invalid_state":
        raise HTTPException(status_code=409, detail={"code": "INVALID_STATE", "details": value,
                                                    "message": "Control 통과 후 Review 상태인 의견만 회계사가 승인·반려할 수 있습니다."})
    if outcome == "already_decided":
        raise HTTPException(status_code=409, detail={"code": "ALREADY_DECIDED", "message": "이미 회계사 결정이 기록되었습니다."})
    return value


# Serve the prototype UI and API from one local origin. Keep this mount last so
# the API routes above take precedence over the static file handler.
FRONTEND_DIR = (
    Path(__file__).resolve().parents[2]
    / "Atech_backend_handoff_v0.1"
    / "Atech_backend_handoff"
    / "frontend"
)
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
