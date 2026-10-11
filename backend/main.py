"""FastAPI host for the existing frontend; business APIs belong to the backend team."""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.routers.case_actions import router as case_router
from backend.routers.review import ReviewError
from backend.routers.review import router as review_router

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PUBLIC_FILES = {"styles.css", "config.js", "api.js", "app.js"}

app = FastAPI(title="A테크 결산검토 지원", version="0.2.0")


@app.get("/health", tags=["server"])
def health():
    return {"status": "ok", "service": "atech-frontend"}


app.include_router(review_router)
app.include_router(case_router)


@app.exception_handler(ReviewError)
async def review_error(request: Request, error: ReviewError):
    return JSONResponse(
        status_code=error.status,
        content={
            "error": {
                "code": error.code,
                "message": error.message,
                "details": getattr(error, "details", {}),
                "retryable": error.retryable,
            }
        },
    )


@app.api_route("/api/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unimplemented_api(path: str):
    return JSONResponse(
        status_code=501,
        content={
            "error": {
                "code": "NOT_IMPLEMENTED",
                "message": "이 업무 API 경로는 지원하지 않습니다. API 명세의 주소를 확인하세요.",
                "details": {},
                "retryable": False,
            }
        },
    )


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
