# 기존 프론트와 받은 백엔드의 연결 계층

실행 진입점은 `backend.main:app`입니다. 루트 `frontend/`의 기존 화면을 제공하고, 기존 프론트 HTTP 계약을 `backend/src/atech_review`와 `backend/src/changhoon_review`의 실제 분석에 연결합니다. 설치와 실행은 [프로젝트 README](../README.md)를 참고하세요.

- `routers/review.py`: 자료 묶음, 업로드, Manifest, 실행, Case·원장·파일·이력 조회 및 재시도.
- `routers/case_actions.py`: 회계사 결정, 추가자료 요청, PDF 미리보기 및 개별 재검토.
- `services/store.py`: 로컬 SQLite JSON 저장소. 기본 경로는 `outputs/ui`, 테스트 시 `ATECH_STORAGE_DIR`로 분리합니다.
- `services/analysis.py`: 불변 입력 스냅샷, 별도 워커 실행, 상태 복원과 결과 저장.
- `services/result_adapter.py`: 실제 Stage 1~6 결과를 기존 프론트 DTO로 변환합니다. 백엔드가 정한 상태·권한을 유지합니다.
- `services/reevaluation.py`: 개별 Case의 새 버전 생성과 실패 시 이전 결과 보존.
- `workers/full_review.py`: 업로드한 입력 폴더를 전체 파이프라인에 전달합니다.
- `workers/case_review.py`: 반려의 복귀 단계 또는 추가자료에 따라 해당 Case를 다시 검토합니다.

분석 워커의 `ATECH_RUN_SOURCE_DIR`와 `ATECH_SOURCE_DIR`는 해당 실행의 입력 폴더로 설정합니다. 실행 전용 `ATECH_RUN_SOURCE_DIR`가 `.env`의 기본 자료 경로보다 우선합니다. 원문 검증이 저장소의 기본 `data/raw` 대신 **실제로 업로드한 자료**를 확인하도록 하기 위한 설정입니다. API 키·LLM 오류 원문·서버 파일 경로는 프론트 응답에 포함하지 않습니다.

업로드는 multipart 파일과 `relative_paths`를 사용합니다. 실행·결정·재검토 요청은 `Idempotency-Key`로 중복 처리와 다른 본문 충돌을 막습니다. 수정 작업은 `expected_case_version`과 서버가 반환한 `allowed_actions`를 확인합니다. 회계사 승인은 받은 백엔드의 통제 통과 여부와 상태 검증을 그대로 거칩니다.

분석 전체의 완료와 개별 Case 성공 여부는 다릅니다. 일부 Case가 실패해도 전체 결과 목록을 조회할 수 있으며, 실패한 Case는 `Failed`로 표시하고 승인 권한을 주지 않습니다. 정규화·증빙·계산·회계 검토의 원본 JSON은 실행 폴더에 보존합니다.

`GET /api/v1/jobs/{id}`와 실행 조회는 워커 결과를 DB에 반영합니다. 재검토 실패 시 버전을 올리지 않습니다. 요청 초안과 발송 기록은 저장 기능이며 실제 발송 기능이 아닙니다. 인증·다중 사용자·운영 배포는 이 로컬 프로토타입 범위에 포함하지 않습니다.

구현된 API는 실행 서버의 `/docs`에서 확인하세요. 정의되지 않은 업무 경로는 501을 반환합니다.

전체 실행 워커는 `outputs/ui/runs/<run_id>/<attempt_id>/token_usage.json`에 CrewAI가 보고한 단계별 입력·출력·캐시 토큰과 호출 수를 기록합니다. 재호출도 집계하며 캐시 토큰은 입력 토큰의 일부이므로 총합에 중복해서 더하지 않습니다. `finished`는 집계 종료 여부이며 분석 성공 여부는 `progress.json`으로 확인합니다. 개별 Case 재검토는 이 전체 실행 집계에 포함하지 않습니다.
