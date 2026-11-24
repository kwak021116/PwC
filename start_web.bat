@echo off
chcp 65001 >nul
setlocal
rem 두 번 누르면 웹 화면을 띄운다: 서버가 꺼져 있으면 새 창에서 켜고, 응답하면 브라우저를 연다.
rem 서버 창을 닫으면 서버가 꺼진다. 다른 포트: set PORT=8010 후 실행.

cd /d "%~dp0"
if "%PORT%"=="" set PORT=8000
set "URL=http://localhost:%PORT%"

where uv >nul 2>nul
if errorlevel 1 (
  echo [오류] uv를 찾지 못했습니다. https://docs.astral.sh/uv/ 에서 설치한 뒤 다시 실행하세요.
  pause
  exit /b 1
)
if not exist ".venv" (
  echo 처음 실행이라 패키지를 설치합니다...
  uv sync
  if errorlevel 1 (
    echo [오류] 패키지 설치에 실패했습니다.
    pause
    exit /b 1
  )
)
if not exist ".env" echo [주의] .env 파일이 없습니다. 화면은 열리지만 API 키가 없어 분석 실행은 실패합니다.

curl -s -m 2 -o nul "%URL%/api/v1/settings"
if not errorlevel 1 (
  echo 서버가 이미 켜져 있어 화면만 엽니다: %URL%
  goto open
)

echo 서버를 켜는 중입니다 (포트 %PORT%)...
start "ATech 서버 - 이 창을 닫으면 서버가 꺼집니다" cmd /k "uv run --no-sync uvicorn atech_review.web.app:app --port %PORT%"

for /l %%i in (1,1,90) do (
  curl -s -m 2 -o nul "%URL%/api/v1/settings"
  if not errorlevel 1 goto open
  ping -n 2 127.0.0.1 >nul
)
echo [오류] 90초 안에 서버가 응답하지 않았습니다. 서버 창의 메시지를 확인하세요.
pause
exit /b 1

:open
if "%NO_BROWSER%"=="1" exit /b 0
start "" "%URL%"
exit /b 0
