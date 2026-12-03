# A테크 결산검토 지원 시스템

삼일PwC 회계사의 결산검토를 지원하는 수업용 프로토타입입니다. 원장과 계약서·증빙을 읽어 계약 단위로 전수 검토합니다.

**원칙:** 해석은 에이전트가, 검증은 코드가. 구조는 [docs/architecture.md](docs/architecture.md), 작업 방식은 [docs/development.md](docs/development.md)에 있습니다.

> 구버전 파이프라인(원장 스크리닝 → 증빙 검토 → 계산)은 지웠습니다 (`main` 브랜치와 Git 이력에 남아 있음). 화면(`frontend/`)은 새 그래프에 다시 연결했습니다.

## 구성

| 노드 | 상태 | 코드 | 문서 |
| --- | --- | --- | --- |
| 0번 원장 정규화 | 완료 | `backend/src/atech_review/intake.py` | [0-원장정규화](docs/nodes/0-원장정규화.md) |
| 1번 매칭 | 완료 | `backend/src/atech_review/matching/` | [1-매칭](docs/nodes/1-매칭.md) |
| 2번 계약·증빙 검토 | 완료 | `backend/src/atech_review/contract_review/` | [2-계약증빙검토](docs/nodes/2-계약증빙검토.md) |
| 의견 생성 서브에이전트 (RAG → 3번 → 4번 서브그래프) | 구현 (3·4번은 팀원의 CrewAI, RAG는 팀원 벡터DB를 3번보다 먼저 검색 + 판정 1회. 3번이 조항을 인용해 쓰고 4번이 RAG 근거로 검수, 수정 요청이면 1회 다시 씀) | `graph/opinion.py`, `graph/rag.py`, `backend/src/changhoon_review/` | [architecture](docs/architecture.md#의견-생성-서브에이전트-opinion-서브그래프) |
| LangGraph 전체 그래프 | 완료 | `backend/src/atech_review/graph/` | [architecture](docs/architecture.md#langgraph-흐름) |
| 화면 다시 연결 | 완료 (프로젝트 → 회차 → 탭 구조) | `backend/src/atech_review/web/`, `frontend/` | [web-연결](docs/web-연결.md) |

| 폴더 | 내용 |
| --- | --- |
| `backend/config/` | 설정. LLM은 `llm.yaml` 한 곳에서만 관리 |
| `backend/src/llm_runtime/` | 모든 LLM 호출이 거치는 곳 |
| `backend/tests/` | 자동 테스트 (외부 LLM 호출 없음) |
| `tools/evaluation/` | 1번 매칭 평가 (`evaluate_matching.py`), 그래프 결과 채점 (`score_review.py`) |
| `frontend/` | 화면 (`atech_review.web` 서버가 제공) |
| `data/` | 수업용 입력 자료·평가 세트 (git 제외, 각자 둠) |

## 현재 성능 (2026-12-03, main)

평가 세트 3회씩, 의견 생성까지 켠 결과입니다 (`tools/evaluation/score_review.py`로 채점).

| 세트 | 1번 매칭 정밀도 / 재현율 | 2번 사례 맞음 | 2번 정밀도 / 재현율 |
| --- | --- | --- | --- |
| A·B·C | 0.986~1.000 / 1.000 | 107/108 | 1.000 / 1.000 (오탐 0) |
| D | 1.000 / 0.982 | 37/54 | 0.806 / 0.926 |

2번 정밀도·재현율은 오류 판정과 회계사 확인 요청을 "잡은 것"으로 셉니다. 1번은 계약 묶음에 붙인 회사 기장 기록까지 셉니다.
자세한 수치와 남은 과제는 [작업기록_2026-12-03](docs/작업기록_2026-12-03.md), 그 전 경과는 [작업기록_2026-12-02_03](docs/작업기록_2026-12-02_03.md)에 있습니다.

## 설치

```powershell
uv sync
Copy-Item .env.example .env   # .env에 OPENAI_API_KEY 입력. 기존 .env가 있으면 덮어쓰지 않는다
```

API 키는 `.env`에서 서버 코드만 읽고 Git에 올리지 않습니다. 실제 실행은 LLM 비용이 듭니다 (문서 해석·읽기 계획은 캐시).

## 실행

```powershell
cd backend
uv run --no-sync python -m atech_review.graph --data-dir ..\data\raw                # 전체 (0·1·2번 → 의견 생성 → 사람 검토 → 저장)
uv run --no-sync python -m atech_review.graph --data-dir ..\data\raw --no-opinion   # 의견 생성 입력까지 (CrewAI 비용 없음)
uv run --no-sync python -m atech_review.matching.run --data-dir ..\data\raw          # 0번 → 1번
uv run --no-sync python -m atech_review.contract_review.run --data-dir ..\data\raw   # 0번 → 1번 → 2번
uv run --no-sync python -m pytest -q tests
```

화면은 프로젝트 루트에서 서버를 켜고 http://localhost:8000 으로 엽니다 ([web-연결](docs/web-연결.md)).

```powershell
uv run --no-sync uvicorn atech_review.web.app:app --port 8000
```

결과는 `outputs/` 아래에 실행마다 폴더로 저장됩니다 (그래프는 `outputs/graph/<실행>/`). 정답 파일(`_강사용/`, `평가자전용/`)은 입력으로 쓰지 않습니다.
