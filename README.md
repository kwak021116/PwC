# A테크 결산검토 지원 시스템

삼일PwC 회계사의 결산검토를 지원하는 수업용 프로토타입입니다. FastAPI 서버에 HTML·CSS·JavaScript SPA를 연결하고, CrewAI 기반 분석으로 원장과 계약서·증빙을 검토합니다. 화면용 목업 모드는 제거했고 실제 API만 사용합니다.

> **구조 개편 중:** 이 README는 현재 실행되는 구버전 파이프라인(원장 스크리닝 → CrewAI 증빙 검토)을 설명합니다.
> 새 구조(계약서 ↔ 원장 매칭 → 계약 단위 전수 검토, LangGraph 기반)는 [docs/architecture.md](docs/architecture.md),
> 개발 방식은 [docs/development.md](docs/development.md)를 참고하세요.

## 설치 및 실행

프로젝트 루트에서 **Python 3.12**로 실행하세요. 웹 화면 실행에는 Node.js 설치나 프론트 빌드가 필요하지 않습니다.

macOS / Linux:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
# .env에 실제 OPENAI_API_KEY 입력
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8080 --reload
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# .env에 실제 OPENAI_API_KEY 입력
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8080 --reload
```

이미 설치했다면 마지막 서버 명령만 실행하세요. 종료는 `Ctrl+C`입니다. 기존 `.env`가 있으면 덮어쓰지 마세요.

- 화면: [http://localhost:8080](http://localhost:8080)
- 실제 HTTP API 명세: [http://localhost:8080/docs](http://localhost:8080/docs)

모델·추론 강도·처리 등급·예산 등 모든 LLM 설정은 [`backend/config/llm.yaml`](backend/config/llm.yaml) 한 곳에서 관리하며, 코드는 `backend/src/llm_runtime`을 통해서만 LLM을 호출합니다. `.env`에는 `OPENAI_API_KEY`만 둡니다. `CREWAI_DISABLE_TELEMETRY=true`, `CREWAI_TRACING_ENABLED=false`, `OTEL_SDK_DISABLED=true`는 외부 통계·추적 기능을 끄는 옵션이며 로컬 검토 결과·토큰 집계는 유지됩니다. 분석 워커의 추적은 기본 비활성화이며, `.env`에 `CREWAI_TRACING_ENABLED=true`를 명시하면 tracing과 OpenTelemetry를 활성화합니다. API 키는 서버에서만 사용하고 Git에 올리지 않습니다. 실제 분석은 LLM API 비용이 발생합니다.

## 자료 준비와 사용 순서

저장소의 `data/raw/`에는 실행을 확인할 수 있는 수업용 입력 자료 13개(PDF·Excel)가 포함되어 있습니다. 기본 분석 경로로도 사용되며, 웹에서는 이 파일들을 직접 선택하거나 다른 자료 폴더를 업로드할 수 있습니다. `.env`와 API 키는 저장소에 포함하지 않습니다.

1. **결산검토 업로드**에서 PDF·Excel 파일 또는 자료 폴더를 선택합니다.
2. 자료 등록 후 검토가 자동으로 시작됩니다. 필수 Excel 3개는 아래 이름을 유지하세요.
   - `2026_매출원장.xlsx`
   - `2026_비용원장.xlsx`
   - `A테크_2026_재무요약.xlsx`
3. 정규화 → 후보 선정 → 계약·증빙 검토 → 계산 → 회계 검토 → 통제 검증 순서로 진행 상태를 확인합니다.
4. 완료 후 **결산검토 목록으로 이동하기** 버튼으로 결과를 엽니다.
5. 목록·대시보드·원장 거래·근거자료·검토 결정·추가자료 요청을 확인합니다.

현재 결산일 설정은 **2026.12.31**입니다. 자료 폴더의 `_강사용`, `ground_truth`, 숨김 파일은 접수에서 제외합니다. 재무정보와 월별 매출은 업로드한 재무요약 Excel 기준입니다.

완료된 자료는 업로드 대기 목록에서 제외되고 새 실행에 재사용되지 않습니다. 새 업로드는 별도 자료 묶음으로 등록합니다. 이전 결과와 원본은 서버에 남지만, 현재 화면에서 이전 자료 묶음을 선택해 다시 여는 기능은 아직 제공하지 않습니다.

## 분석 및 검토 원칙

CrewAI의 주요 역할은 후보 가지치기, 증빙 검토, 회계 검토 초안, 통제 검증입니다. 비표준 원장 열 이름은 조건부 열 매핑 Agent가 처리하고, 정규화·산술 계산·구조 검증은 Python 코드가 수행합니다. 각 단계의 구조화된 결과를 Python 파이프라인이 다음 단계로 전달합니다.

Case 수·계산값·판단은 실제 분석 결과를 사용합니다. 자료 부족은 판단 보류로, 기술적 처리 오류는 검토 실패로 구분합니다. 검토의견 승인은 회계사 결정을 기록하며 전표를 반영하지 않습니다. 반려·자료 추가는 새 버전 재검토로 연결되고 실패하면 이전 결과를 유지합니다. 추가자료 요청은 초안·외부 발송 사실만 기록하며 이메일·메시지를 발송하지 않습니다.

## 폴더 구조

| 경로 | 역할 |
| --- | --- |
| `frontend/js/core/`, `frontend/js/pages/` | 상태·API 조회·업무 작업·화면 렌더링 |
| `frontend/css/`, `frontend/assets/images/` | 스타일과 로고 |
| `frontend/api.js`, `frontend/config.js` | 실제 HTTP 요청과 연결 설정 |
| `backend/main.py` | 프론트와 API를 제공하는 서버 진입점 |
| `backend/routers/`, `backend/services/` | API·저장·실행 관리·결과 변환·재검토 |
| `backend/workers/` | 전체 분석·개별 Case 재검토 프로세스 |
| `backend/src/atech_review/` | 정규화·후보 선정·증빙·계산 |
| `backend/src/changhoon_review/` | 회계 검토·통제 검증·결정 저장 |
| `backend/config/` | 분석 규칙·Agent·Task·프롬프트 설정 |
| `backend/tests/`, `frontend/tests/` | 자동 테스트; 프론트 fixture는 테스트에만 사용 |
| `tools/evaluation/` | 평가·결과 추적·입력 변형 도구 |
| `scripts/` | 로컬 실행 스크립트 |
| `docs/` | 팀 설계 문서 (아키텍처·개발 방식) |

`data/raw/`의 수업용 입력 13개는 포함합니다. 그 밖의 `data/` 자료, 강사용 자료, 실행 스냅샷, 스크린샷, 결과물, DB, `.env`, `.venv`, `node_modules`는 Git에서 제외합니다. 로컬 파일은 삭제하지 않습니다. 웹 API 문서는 서버의 `/docs`에서 확인할 수 있습니다.

## 결과 저장과 재시작

- `outputs/ui/review.sqlite3`: 자료 묶음·실행·화면 결과·요청·검토 이력
- `outputs/ui/files/`: 업로드 원본
- `outputs/ui/runs/`: 실행별 입력 사본·분석 결과·로그·`token_usage.json`
- `outputs/ui/jobs/`: 개별 Case 재검토 자료와 결과
- `outputs/agent_reviews.sqlite3`: 회계 검토 결과와 회계사 결정

화면 새로고침이나 웹 서버 재시작 후에도 저장된 결과를 조회합니다. 분석 워커는 별도 프로세스로 실행하며 진행 파일을 통해 상태를 복원합니다. 워커가 중단되면 실패·재시도를 표시합니다. 초기화는 브라우저의 선택 상태를 비우며 서버 결과는 보존합니다.

## 개발 및 테스트

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
CREWAI_STORAGE_DIR="$PWD/outputs/test-crew" OTEL_SDK_DISABLED=true CREWAI_TRACING_ENABLED=false .venv/bin/python -m pytest -q
npm ci
npm run test:frontend
npm run format:check
```

자동 테스트는 외부 LLM을 호출하지 않습니다. 코드 정리에는 `npm run format`을 사용합니다.

원본자료가 필요한 분석·일부 HTTP 통합 테스트는 자료가 없으면 건너뜁니다. 전체 검증이 필요하면 팀이 공유한 합성자료 13개를 `data/raw/`에 복사하고, 로컬 재현 스냅샷을 `snapshots/stage12/raw/run1/`부터 `run3/`까지 준비하세요. 스냅샷이 없는 새 환경에서는 `.venv/bin/python -m atech_review.handoff --make-snapshots 3`로 생성할 수 있으며, 이 명령은 실제 LLM을 호출합니다. 평가 도구를 쓰려면 팀이 가진 강사용 정답을 `_강사용/Ground_Truth.json`에 별도로 준비하세요.

인증·다중 사용자·운영 배포는 현재 로컬 프로토타입 범위에 포함되지 않습니다.

## 검토 규칙과 사례 평가

`backend/config/evidence_rules.yaml`의 `review_policies`는 기간귀속·리베이트·유지보수의 증빙·계산·판정 기준입니다. 증빙 Task에는 문서 단서에 해당하는 기준을, 회계 검토 Task에는 해당 검토 유형의 기준을 전달합니다. Agent·Task YAML을 함께 수정하면 실제 LLM 실행을 다시 확인해야 합니다.

기대 판정은 평가용 JSON에만 두고 Agent 입력에는 넣지 않습니다. 다음 명령은 저장된 실제 실행 결과의 상태·계산액·통제 검수·증빙 처리 성공 여부를 비교합니다. 평가 JSON은 `counterparty_code`, `risk`, `evidence`, `status`, 선택적인 `calculated_amount_krw`, `label`을 가진 항목 배열입니다.

```bash
python tools/evaluation/evaluate_reference_cases.py <실행결과폴더> --expected <평가기준.json> --output <평가결과.json>
```

기술적 증빙 처리 실패는 정상적인 자료 부족 Pending으로 인정하지 않습니다. 대표 사례 평가와 추가 후보의 선정 타당성 평가는 구분합니다. 이전 결과는 새 규칙으로 소급 변경하지 않으며, 새 업로드·실행에 새 규칙을 적용합니다.
