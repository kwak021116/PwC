"""FastAPI host for the existing frontend; business APIs belong to the backend team."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PUBLIC_FILES = {"styles.css", "config.js", "mock-data.js", "mock-api.js", "api.js", "app.js"}

app = FastAPI(title="A테크 결산검토 프론트 서버", version="0.1.0")


@app.get("/health", tags=["server"])
def health():
    return {"status": "ok", "service": "atech-frontend"}


# Include the team's business router here before the unimplemented-API fallback.
# app.include_router(review_router, prefix="/api/v1")
@app.api_route("/api/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unimplemented_api(path: str):
    return JSONResponse(status_code=501, content={"error": {
        "code": "BACKEND_NOT_CONNECTED",
        "message": "업무 API가 아직 연결되지 않았습니다. 목업 모드를 사용하거나 실제 백엔드 주소를 설정하세요.",
        "details": {}, "retryable": False,
    }})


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
