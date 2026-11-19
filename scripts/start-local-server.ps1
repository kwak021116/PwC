$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$envFile = Join-Path $projectRoot ".env"

if (-not (Test-Path -LiteralPath $python)) {
    throw "통합본 가상환경을 찾을 수 없습니다: $python"
}
if (-not (Test-Path -LiteralPath $envFile)) {
    throw "통합본 .env 파일을 찾을 수 없습니다: $envFile"
}

$pythonCode = @'
import os
from pathlib import Path

# Ignore inherited PowerShell/Windows credentials in this child process only.
for name in tuple(os.environ):
    if name.upper().startswith(("OPENAI_", "AZURE_OPENAI_")):
        os.environ.pop(name, None)

from dotenv import load_dotenv

project_root = Path.cwd()
load_dotenv(project_root / ".env", override=True)
if not os.getenv("OPENAI_API_KEY"):
    raise SystemExit("통합본 .env에 OPENAI_API_KEY가 없습니다.")

print(f"프로젝트 .env 적용: {project_root / '.env'}", flush=True)
import sys
sys.path.insert(0, str(project_root / "backend" / "src"))
from llm_runtime import load_llm_settings
print(f"모델: {load_llm_settings().model} (backend/config/llm.yaml)", flush=True)

import uvicorn

uvicorn.run("backend.main:app", host="127.0.0.1", port=8080, reload=False)
'@

Push-Location -LiteralPath $projectRoot
try {
    & $python -c $pythonCode
    if ($LASTEXITCODE -ne 0) {
        throw "서버가 종료 코드 $LASTEXITCODE 로 끝났습니다."
    }
}
finally {
    Pop-Location
}
