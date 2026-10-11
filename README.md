# A테크 결산검토 지원 시스템

A테크의 결산자료를 바탕으로 검토 대상 거래와 근거자료를 확인하고, 회계사의 검토 결정을 기록하는 수업용 프로토타입입니다. 삼일PwC 스타일의 프론트엔드와 백엔드 연결용 API 계층이 준비되어 있습니다.

**기존 `frontend/` 화면과 `backend.main` FastAPI는 목업 모드입니다.** 통합 분석 파이프라인은 별도 실행 경로로 추가되어 있으며 위 안내 문서를 참고하세요.

> **통합 파이프라인 안내:** 이 저장소에는 1~6단계 통합 코드도 추가되어 있습니다. 실행과 상세 구조는 [README-INTEGRATED.md](README-INTEGRATED.md)와 [INTEGRATION.md](INTEGRATION.md)를 참고하세요. 기존 `frontend/` + `backend.main` 프로토타입의 실행 절차는 아래 설명을 따릅니다.

## 처음 실행하기

Python 3.10 이상이 필요합니다. 화면 실행에는 Node.js나 프론트 빌드가 필요하지 않습니다.

```sh
git clone https://github.com/kwak021116/PwC.git
cd PwC
```

### macOS / Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8080 --reload
```

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8080 --reload
```

브라우저에서 [http://localhost:8080](http://localhost:8080)을 엽니다. 서버 상태는 [/health](http://localhost:8080/health), 구현된 API 문서는 [/docs](http://localhost:8080/docs)에서 확인합니다. 현재 `/docs`에는 업무 분석 API가 구현되어 있지 않습니다.

다시 실행할 때는 마지막 `uvicorn` 명령만 입력합니다. 종료는 `Ctrl+C`, 포트 변경은 명령의 `8080`을 수정하면 됩니다. HTML·CSS·JS 수정 후에는 브라우저를 새로고침하세요.

## 동료가 가진 원본 자료 넣기

원본 Excel·PDF, 설계 PDF, 전달 ZIP과 개발 스크린샷은 Git에 올리지 않습니다. 목업 코드와 화면 로고는 포함합니다.

공유받은 A테크 자료 중 **Excel 3개와 PDF 10개를 `frontend/assets/` 바로 아래에 복사**하세요. 하위 폴더에 넣지 말고 원래 파일명을 유지합니다. 파일명·경로 기준은 `frontend/mock-data.js`의 `content_url`입니다. 설계 참고 PDF가 필요하면 별도로 공유받은 파일을 확인하세요.

원본 파일을 넣지 않아도 화면과 예시 Case는 실행됩니다. 다만 원본 PDF 보기와 Excel 다운로드에는 해당 파일이 필요합니다. 로컬에 복사한 자료는 `.gitignore`로 제외됩니다.

## 화면을 확인하는 순서

1. 최초 진입은 자료가 없는 **결산검토 업로드** 화면입니다.
2. **A테크 예시자료로 체험**을 눌러 예시자료의 검토 흐름을 실행합니다.
3. 업로드 화면에서 진행 상태를 확인합니다. 완료되어도 자동으로 다른 페이지로 이동하지 않습니다.
4. **결산검토 목록으로 이동하기**를 눌러 4개 Case와 상세 검토 화면을 확인합니다.
5. 사이드바에서 대시보드, 자료, 추가자료 요청과 이력을 확인합니다.

목업 상태는 브라우저 `localStorage`에 저장되어 새로고침 후 복원됩니다. 처음부터 다시 확인하려면 해당 주소의 사이트 저장 데이터를 삭제하세요. 포트가 다르면 저장 상태도 별개입니다.

| 화면 | 역할 |
| --- | --- |
| 결산검토 업로드 | 파일·폴더 등록과 검토 실행 진행 상태 |
| 결산검토 목록 | 완료된 실행의 Case 조회, 검색, 상태 필터와 상세 검토 |
| 검토 대시보드 | 완료된 실행의 재무정보, 월별 매출과 검토 현황 |
| 원장/증빙자료 | 등록 자료와 원본 예시파일 확인 |
| 추가자료 요청 | 요청 초안 저장과 외부 발송 사실 기록 |
| 실행·검토 이력 | 실행 및 검토 작업 기록 |

분석 전에는 목록·대시보드·자료·요청 화면에 결과가 없다는 안내를 표시합니다. Case 상세는 검토 요약 / 원장 거래 / 근거자료 / 검토 기록으로 나뉩니다. 근거자료 탭에서는 원장을 제외하고 계약서 등 증빙을 표시합니다.

## 목업 데이터의 범위

- 제공된 A테크 자료의 매출 100건, 비용 50건과 Excel 3개·PDF 10개를 사용합니다.
- 예시 실행에서는 4개 Case에 거래 17건이 연결되고, 미선정 거래는 133건입니다.
- 대시보드의 재무 수치와 월별 매출은 **재무요약 Excel** 기준입니다. 원장을 합산한 분석 결과와 구분해야 합니다. 2025년 월별 매출도 재무요약에 있는 값이며, 2025년 매출원장을 사용한 것이 아닙니다.
- 직접 선택한 파일은 목업에서 **파일 정보만 접수**합니다. 원본 저장이나 내용 분석은 하지 않으며, 완료 후 Case는 0건입니다. 예시 Case를 임의 업로드 결과로 채우지 않습니다.
- 승인·반려·재평가와 요청 기록은 화면 흐름을 확인하는 목업입니다. 검토의견 승인 자체가 Case의 검토 완료를 뜻하지 않습니다.
- 이메일·메시지를 실제로 발송하지 않습니다. 내보내기 버튼은 현재 UI에 없습니다.

## 폴더 구조와 수정 위치

```text
PwC/
├── frontend/
│   ├── index.html          # 화면 골격과 스크립트 로딩
│   ├── app.js              # 이벤트 연결과 최초 실행
│   ├── js/core/            # 공통 상태·조회·업무 작업·렌더링
│   ├── js/pages/           # 화면별 렌더링
│   ├── styles.css          # CSS import 순서
│   ├── css/                # 실제 스타일
│   ├── config.js           # mock/live와 API 주소 설정
│   ├── api.js              # 프론트 공통 API 계층
│   ├── mock-api.js          # 목업 동작
│   ├── mock-data.js         # 예시 데이터
│   ├── assets/             # images/ 로고 + 로컬에 복사할 Excel·PDF
│   └── tests/              # 프론트 테스트
├── backend/
│   ├── main.py             # FastAPI 앱과 정적 파일 제공
│   ├── routers/            # 업무 API를 구현할 위치
│   ├── services/           # 분석·업무 처리 구현 위치
│   ├── schemas/            # 요청·응답 스키마 구현 위치
│   └── tests/
├── docs/backend-handoff/   # 팀 API 협의안과 응답 예시
├── screenshots/            # 로컬 개발 캡처 (Git 제외)
├── archive/                # 로컬 이전 코드 (Git 제외)
├── requirements.txt        # 서버 실행 의존성
├── requirements-dev.txt    # 서버 테스트 의존성
└── package.json            # 프론트 테스트·포맷 명령
```

화면 수정은 `frontend/js/pages/`, 공통 처리 수정은 `frontend/js/core/`, 스타일 수정은 `frontend/css/`에서 시작하세요. `app.js`와 `styles.css`는 진입 파일입니다. 목업 두 파일은 분할하지 않았습니다.

프론트는 HTML·CSS·JavaScript 기반 SPA이며 별도 번들러를 사용하지 않습니다. 사이드바와 필터 전환은 현재 화면에서 처리합니다. 스크립트와 CSS의 로딩 순서는 유지해야 합니다. 자세한 수정 위치는 [프론트 README](frontend/README.md)를 참고하세요.

## 백엔드 팀이 확인할 내용

먼저 [화면·업무규칙](docs/backend-handoff/01-화면과-업무규칙.md), [API 협의안](docs/backend-handoff/02-API-협의초안.md), [응답 예시](docs/backend-handoff/examples/)를 확인하세요. 팀은 이 계약을 기준으로 개발하기로 합의했습니다. 예시의 금액과 결론은 분석 코드에 하드코딩할 값이 아닙니다.

백엔드는 파일 저장·분석, Case 선정, 금액 계산, 검토 상태 및 권한 검증을 담당합니다. 프론트는 응답 데이터와 `allowed_actions`를 기준으로 화면과 버튼을 표시합니다. 실행 상태는 polling으로 조회하며 검토 작업에는 Case 버전을 전달합니다.

### 같은 FastAPI 앱에 연결

1. `backend/routers/`, `services/`, `schemas/`에 업무 코드를 구현합니다.
2. `backend/main.py`의 **미구현 API fallback보다 위**에 `/api/v1` 업무 라우터를 등록합니다.
3. `frontend/config.js`에서 `mode: "live"`로 변경합니다. `apiBaseUrl: "/api/v1"`은 유지합니다.

현재 미구현 `/api/v1/*` 경로는 `501 BACKEND_NOT_CONNECTED`를 반환합니다. 실제 API가 준비되기 전에 live로 바꾸면 업무 화면을 사용할 수 없습니다.

### 별도 서버에 연결

`frontend/config.js`에서 `mode`를 `live`, `apiBaseUrl`을 동료 서버 주소(예: `http://localhost:8000/api/v1`)로 설정합니다. 백엔드 프레임워크는 FastAPI일 필요가 없습니다. 다른 출처라면 서버의 CORS와 인증 정책을 맞추고, 필요 시 `credentials`나 `api.js` 요청 헤더를 조정합니다.

`datasetId`는 기본 `null`이며 신규 자료 등록 시 생성·복원하는 흐름입니다. 고정 데이터셋을 사용할 경우 실제 서버 ID를 설정합니다. live 모드에서 오류가 발생해도 목업으로 자동 전환하지 않습니다. 실제 서버와의 연동 검증은 백엔드 구현 후 진행합니다. [백엔드 README](backend/README.md)에 연결 위치를 정리했습니다.

## 개발용 검증

아래 명령은 프로젝트 루트에서 실행합니다. 프론트 검증에는 Node.js 20 이상이 필요합니다.

```sh
npm ci
npm run test:frontend
npm run format:check
```

코드를 자동 정리할 때는 `npm run format`을 사용합니다.

서버 테스트(macOS / Linux):

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s backend/tests -v
```

Windows에서는 `.venv/bin/python`을 `.\.venv\Scripts\python.exe`로 바꾸세요. 테스트는 목업/API 계약, 로딩·필터 전환, 분할 파일 연결, 정적 파일 제공과 미구현 API 응답을 확인합니다. 실제 AI 분석 정확도를 검증하는 테스트는 아닙니다.

별도로 전달된 `Atech_backend_handoff_v0.1.zip`은 이전 시점의 스냅샷입니다. 최신 코드는 이 저장소의 `frontend/`를 기준으로 사용하세요.
