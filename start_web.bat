@echo off
chcp 65001 >nul
setlocal
rem 두 번 누르면 웹 화면을 띄운다: 서버가 꺼져 있으면 새 창에서 켜고, 응답하면 브라우저를 연다.
rem 서버 창을 닫으면 서버가 꺼진다. 다른 포트: set PORT=8010 후 실행.

cd /d "%~dp0"
if "%PORT%"=="" set PORT=8000
set "URL=http://localhost:%PORT%"

uv --version >nul 2>nul
if errorlevel 1 (
  echo [오류] uv를 찾지 못했습니다. PowerShell에서 아래 명령으로 설치한 뒤 창을 새로 열고 다시 실행하세요.
  echo   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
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

rem RAG 벡터DB: 프로젝트 안 rag_chroma가 있으면 영문 경로로 한 번 복사해 쓴다 (Chroma는 한글 경로를 못 읽는다).
set "RAG_HOME=%PUBLIC%\atech_rag"
if not exist "rag_chroma\chroma_db\chroma.sqlite3" goto rag_default
if exist "%RAG_HOME%\chroma_db\chroma.sqlite3" goto rag_set
echo 벡터DB를 %RAG_HOME% 에 복사합니다. 처음 한 번만, 약 330MB...
robocopy "rag_chroma\chroma_db" "%RAG_HOME%\chroma_db" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto rag_fail
:rag_set
set "RAG_CHROMA_ROOT=%RAG_HOME%"
goto rag_done
:rag_fail
echo [오류] 벡터DB 복사에 실패했습니다: %RAG_HOME%
pause
exit /b 1
:rag_default
if not exist "%USERPROFILE%\rag_chroma\chroma_db\chroma.sqlite3" echo [주의] 벡터DB가 없어 회계기준·사례 근거 없이 의견을 만듭니다. rag_chroma 폴더를 함께 받으세요.
:rag_done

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
