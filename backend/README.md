# 백엔드 연결 안내

현재 `main.py`는 프론트 정적 파일과 `/health`를 제공합니다. 업무 분석 API는 아직 구현되지 않았으며 `/api/v1/*` 미구현 경로는 계약 형태의 501 오류를 반환합니다.

설치·실행은 [프로젝트 README](../README.md)를 참고하세요. 서버 진입점은 `backend.main:app`입니다.

## 구현 위치

| 위치 | 역할 |
| --- | --- |
| `routers/` | 업로드·실행·Case·검토·요청 업무 API |
| `services/` | 자료 저장·분석·계산·검토 처리 |
| `schemas/` | 협의한 요청·응답 DTO |
| `tests/` | 서버 테스트 |

앞의 세 폴더는 코드가 들어올 자리만 준비되어 있습니다. 구현 기준은 [화면·업무규칙](../docs/backend-handoff/01-화면과-업무규칙.md), [API 협의안](../docs/backend-handoff/02-API-협의초안.md), [응답 예시](../docs/backend-handoff/examples/)입니다. 예시 결과는 UI 확인용이며 실제 분석의 정답으로 하드코딩하지 않습니다.

## 같은 서버에 업무 라우터 등록

`main.py`의 `unimplemented_api` 선언보다 위, 안내 주석 위치에 라우터를 등록하세요. fallback을 먼저 등록하면 업무 요청이 501로 처리될 수 있습니다.

```python
from backend.routers.review import router as review_router

app.include_router(review_router, prefix="/api/v1")
```

위 예시의 `review.py`는 팀이 구현해야 하는 파일입니다. 라우터 내부 경로에 `/api/v1`을 중복해서 붙이지 마세요. 실제 API를 준비한 후 `frontend/config.js`를 `mode: "live"`로 변경하면 같은 출처의 `/api/v1`로 요청합니다.

별도 서버를 사용해도 됩니다. 협의한 HTTP 계약을 맞추고 프론트 API 주소, CORS와 인증을 설정하면 연결할 수 있습니다.

## 책임과 응답 기준

파일 원본 저장·분석, Case 선정, 금액 계산, 상태 전이와 권한 검증은 서버에서 처리합니다. 프론트는 `run_id`, `case_id`, `case_version`, 상태값과 `allowed_actions`를 기준으로 조회·작업합니다. 업로드는 파일과 `relative_paths`를 multipart로 전달하고 실행 상태는 polling으로 조회합니다. 세부 필드와 오류 형식은 협의안을 기준으로 구현하세요.

현재 테스트는 정적 파일 제공·health·미구현 API 응답만 확인합니다. 업무 API 구현 시 실제 분석·상태 전이 테스트를 추가해야 합니다.

```sh
# 프로젝트 루트, macOS / Linux
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s backend/tests -v
```

Windows에서는 Python 경로를 `.\.venv\Scripts\python.exe`로 바꾸세요.
