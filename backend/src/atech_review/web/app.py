"""웹 서버: `/api/v1`과 프론트 정적 파일.

    cd backend
    uv run --no-sync uvicorn atech_review.web.app:app --port 8000
    (의견 생성 없이: $env:ATECH_WEB_OPINION="0")
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..config import PROJECT_ROOT
from . import runs
from .routes import ReviewError, router

FRONTEND = PROJECT_ROOT / "frontend"
PUBLIC_FILES = {"styles.css", "config.js", "api.js", "app.js"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    runs.recover()
    yield


app = FastAPI(title="A테크 결산검토 지원", version="0.3.0", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok", "service": "atech-review"}


app.include_router(router)


@app.exception_handler(ReviewError)
async def review_error(_: Request, error: ReviewError):
    return JSONResponse(status_code=error.status, content={"error": {
        "code": error.code, "message": error.message, "details": error.details, "retryable": False}})


@app.api_route("/api/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unimplemented(path: str):
    return JSONResponse(status_code=501, content={"error": {
        "code": "NOT_IMPLEMENTED", "message": "지원하지 않는 API 경로입니다.", "details": {}, "retryable": False}})


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")
app.mount("/js", StaticFiles(directory=FRONTEND / "js"), name="frontend-js")
app.mount("/css", StaticFiles(directory=FRONTEND / "css"), name="frontend-css")


@app.get("/{filename}", include_in_schema=False)
def frontend_file(filename: str):
    if filename not in PUBLIC_FILES:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(FRONTEND / filename, headers={"Cache-Control": "no-cache"})
