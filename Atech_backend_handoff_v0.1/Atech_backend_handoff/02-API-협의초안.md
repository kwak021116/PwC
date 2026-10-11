# API 협의 초안 v0.1

아래는 현재 UI 연결을 위한 제안입니다. 구현된 서버나 확정 명세가 아닙니다. 백엔드의 내부 Agent/Task 이름과 저장 구조는 자유롭게 정하고, UI에 제공할 DTO만 합의합니다.

## 공통 계약

- 기본 경로: `/api/v1`. 서버 주소·포트는 팀이 제공합니다.
- JSON UTF-8. 날짜 `YYYY-MM-DD`, 시각은 시간대가 포함된 ISO 8601, UI 표시 시 Asia/Seoul 기준.
- KRW 금액은 원 단위 정수. 비율은 0~1 소수(3% = 0.03). 값 미산정은 `null`; 0과 구분.
- 식별자: `dataset_id`, `file_id`, `manifest_id`, `run_id`, `case_id`, `job_id`, `request_id`. ID의 문자열 규칙에 프론트가 의존하지 않습니다.
- Case는 `(run_id, case_id)`로 조회합니다. 같은 case_id가 다음 실행에 재사용될 수 있습니다. case_version은 해당 실행·Case 안에서 단조 증가합니다.
- `POST` 실행·재시도·결정·재평가는 `Idempotency-Key` 헤더를 사용하도록 제안합니다. 같은 키/본문 재전송은 같은 접수 결과 반환; 같은 키의 다른 본문은 409. 서버에서 범위·유효기간 확정 필요.
- 승인·반려·재평가의 body에 `expected_case_version` 필수. 서버에서 원자적으로 확인하며 프론트 비교만으로 처리하지 않습니다.
- 요청을 접수한 비동기 작업은 202 + job_id 반환. 접수는 완료가 아닙니다. 작업 성공 후에만 새 case_version을 공개합니다. 실패하면 기존 결과는 보존하고 작업 오류를 표시합니다.
- 진행 조회는 우선 polling 제안: 화면 활성 중 1초 간격, 완료·실패 시 중지. SSE 전환은 선택 사항입니다.
- 목록 응답은 `{items, total, page, page_size}`. 초기 4개뿐이어도 데이터가 늘어날 수 있으므로 page/page_size 계약을 고정합니다.
- 로그인은 현재 프론트 범위 밖입니다. 필요한 경우 인증 방식·역할·401/403 처리·CORS 허용 origin을 팀에서 정합니다. 브라우저에 LLM 키를 전달하지 않습니다.

## 엔드포인트 목록

| Method / 경로 | 입력 | 성공 응답 | 화면 |
|---|---|---|---|
| POST `/datasets` | JSON `{client_name, closing_date}` | 201 `{dataset_id, client_name, closing_date}` | 입력 자료 묶음 생성 |
| POST `/datasets/{dataset_id}/files` | multipart: `files` 여러 개 + `relative_paths` JSON 배열(순서 일치) | 200 `{accepted:[file], excluded:[{name,reason}], errors:[{name,code,message}]}` | 폴더/파일 접수 |
| GET `/datasets/{dataset_id}` | 없음 | 200 자료 목록·파싱 상태·재무요약·원장 건수 | 대시보드/자료 목록 |
| GET `/datasets/{dataset_id}/ledgers` | query: `type=sales\|expenses`, page, page_size | 200 정규화 거래 목록 | 전체 원장 |
| POST `/datasets/{dataset_id}/manifests` | `{closing_date}` | 201 manifest 스냅샷 | 실행 확인 모달 |
| POST `/runs` | `{manifest_id}` | 202 run 초기 상태 | 실행 시작 |
| GET `/runs` | query: dataset_id, page, page_size | 200 실행 목록 | 최근/이전 실행 |
| GET `/runs/{run_id}` | 없음 | 200 단계·집계·완료·실패 | 진행/결과 |
| POST `/runs/{run_id}/retry` | `{}` | 202 run 진행 상태 | 실패 재시도 |
| GET `/runs/{run_id}/cases` | query: status(생략=전체), q, page, page_size | 200 Case 목록 | 검토 목록 |
| GET `/runs/{run_id}/cases/{case_id}` | query: version(생략=최신) | 200 CaseDetail | 상세/이전 버전 |
| POST `/runs/{run_id}/cases/{case_id}/decisions` | `{expected_case_version, decision, memo, return_stage}` | 승인 200 CaseDetail, 반려 202 Job | 승인/반려 |
| POST `/runs/{run_id}/cases/{case_id}/reevaluations` | `{expected_case_version, added_file_ids}` | 202 Job | 자료 추가 후 재평가 |
| GET `/jobs/{job_id}` | 없음 | 200 Job | 반려/재평가 진행 |
| GET `/files/{file_id}/pages/{page_number}` | 1부터 시작하는 페이지 번호 | 200 `{file_id,page_number,text}` | 원문 텍스트 |
| GET `/files/{file_id}/content` | 없음 | 200 원본 파일 바이트 | PDF 열기/Excel 다운로드 |
| POST `/requests` | `{run_id,case_id,expected_case_version,required_items,reason}` | 201 Request | 요청 초안 |
| GET `/requests` | query: dataset_id, status(생략=전체), page, page_size | 200 요청 목록 | 요청 관리 |
| POST `/requests/{request_id}/sent-record` | `{sent_at,note}` | 200 Request | 외부 발송 사실 기록 |
| GET `/runs/{run_id}/activity` | page, page_size | 200 Activity 목록 | 실행·검토 이력 |
| GET `/runs/{run_id}/export` | `format=json\|csv` | 200 다운로드 파일 | 내보내기 |

`sent-record`는 실제 발송을 하지 않습니다. 발송 시각 sent_at은 시간대 포함 ISO 8601, note는 선택입니다. 현재 UI에는 날짜 입력이 없어 연동 시 입력 또는 기록 시각 사용 여부를 정해야 합니다.

## 데이터 모델

### File / Dataset / Manifest

File: `file_id`, `name`, `relative_path`, `kind`(PDF/XLSX), `category`(Ledger/FinancialSummary/Contract/Evidence), `parse_status`(Queued/Running/Completed/Failed), `page_count`(PDF 아니면 null), `content_url`, `sha256`(서버 계산), `error`(없으면 null).

Dataset: `dataset_id`, `client_name`, `closing_date`, `files`, `ledger_counts:{sales,expenses}`, `financial_summary`, `monthly_sales`, `excluded_files`, `errors`. financial_summary 항목은 `metric`, `unit`(KRW/ratio), `prior_year`, `current_year`, `prior_value`, `current_value`, `source:{file_id,sheet}`. monthly_sales 항목은 `month`(1~12), `prior_year`, `current_year`, `prior_amount_krw`, `current_amount_krw`, `source`. 월별매출 미제공 시 빈 배열.

Manifest: `manifest_id`, `dataset_id`, `closing_date`, `files:[{file_id,sha256}]`, `excluded_files`, `rule_version`, `prompt_version`, `model`, `created_at`. 저장 후 입력은 변경되지 않습니다. 파일 추가 후 새 실행은 새 manifest를 생성합니다. 특정 Case 재평가는 새 자료·버전을 provenance에 기록하고 원래 manifest를 덮어쓰지 않습니다.

### Run

`run_id`, `dataset_id`, `manifest_id`, `status`, `started_at`, `finished_at`, `steps`, `counts`, `error`, `retryable`.

- status: Queued / Running / Completed / Failed
- steps: `{key,label,role,status,message,attempt}` 배열
- key 제안: Validation, Normalization, Screening, Evidence, Calculation, Accounting, Control, Finalization
- role: Code / AI / Workflow
- step status: Queued / Running / Completed / Failed / Skipped
- counts: `total_transactions`, `selected_transactions`, `not_selected_transactions`, `case_count`, `review`, `pending`, `closed`, `failed_cases`. 미확정 집계는 null.
- 특정 Case가 Pending이라고 run이 Failed는 아닙니다. 증빙 부족과 기술 오류를 분리합니다.

PDF의 6단계 업무 흐름에 UI의 입력 검증·최종 상태 검증을 추가한 표시 모델입니다. 백엔드 단계가 다르면 이 key로 매핑하거나 함께 수정합니다. Pending Case는 Calculation/Accounting 귀속판정을 건너뛸 수 있고, 나머지 Case의 진행은 계속됩니다.

### CaseListItem

| 필드 | 타입 | 의미 |
|---|---|---|
| run_id / case_id | string | 실행과 Case 식별자 |
| case_version | integer | 확정 결과 버전, 1부터 |
| customer_code / customer_name | string | 거래처 정보 |
| issue | string | 기간귀속/리베이트/유지보수 등 표시명 |
| transaction_amount_krw | integer | 이 Case에 연결한 공급가액 합계 |
| adjustment_amount_krw | integer 또는 null | 조정 검토 대상 금액, 확정 전표 아님 |
| risk | High / Low / Not Assessed | 위험 판정 |
| evidence | Sufficient / Insufficient | 자료 충분성 |
| status | Review / Pending / Closed | 업무 상태 |
| human_decision | Awaiting / Approved / Rejected / NotRequired | 현재 버전 사람 결정 상태 |
| processing_state | WaitingHuman / Completed / Reprocessing / Failed | 현재 처리 진행 |
| linked_transaction_count | integer | 연결 원장 거래 건수 |
| evidence_summary | array | `{label,file_id,present}`. 누락자료의 file_id=null |
| action | string | 후속 조치 |
| allowed_actions | array of string | Approve / Reject / AddEvidence / CreateRequest |

현재 화면의 단일 amount는 연동 시 transaction/adjustment로 분리합니다. B전자에는 조정 후보 174,000,000원과 원장 합계 5,800,000,000원을 함께 표시합니다. 이 변경은 아직 프론트에 적용하지 않았습니다.

### CaseDetail (CaseListItem 확장)

- `selection_reason`, `review_opinion`, `missing_items:[]`
- `transactions`: `{transaction_id,ledger_type,date,customer_code,customer_name,account,item,amount_krw,shipment_date,source:{file_id,sheet,row}}`. 미해당 account/item/shipment_date는 null. row는 Excel의 1-based 실제 행 번호.
- `evidence_links`: `{file_id,name,kind,content_url,page_count,references:[{page_number,section,quote,summary}],link_reason}`. PDF quote는 원문 일치 텍스트, summary는 해석. XLSX는 page 대신 sheet/row 참조를 별도 사용하고 PDF처럼 페이지를 가정하지 않습니다.
- `calculation`: `{status,method,inputs,formula,result,result_unit,source_transaction_ids,source_file_ids}`. status=Completed/Skipped/Failed. 자료 부족이면 Skipped + result=null.
- `timeline`: `{label,date,source_file_id,page_number}` 배열. source_file_id 없으면 null.
- `human_review`: `{decision,case_version,memo,reviewer_id,decided_at}` 또는 null.
- `version_history`: `{case_version,reason,created_at,human_decision}` 배열.
- `control_checks`: `{code,label,passed,message}` 배열. 확인하지 않은 항목 passed=null.

### Decision / Job / Request

Decision 요청:

```json
{"expected_case_version":1,"decision":"Approved","memo":"검토의견 확인","return_stage":null}
```

반려: decision=Rejected, memo는 공백이 아닌 필수 사유, return_stage=Evidence/Calculation/Accounting 필수. 승인 return_stage=null. 사용자 ID·시각은 서버 인증 문맥에서 저장하며 UI가 위조 가능한 값으로 결정하지 않습니다.

Job: `{job_id,run_id,case_id,status,resume_stage,previous_case_version,result_case_version,error}`. status=Queued/Running/Completed/Failed, 미완료 result_case_version=null. 재평가 중 중복 결정을 막고 이미 다른 작업 진행 중이면 409 CASE_BUSY.

Request: `{request_id,dataset_id,run_id,case_id,case_version,required_items:[],reason,status,created_at,sent_at,note}`. status=Draft/Sent. 처음 sent_at=null. 초안은 연결 버전의 스냅샷이며 이후 Case 버전이 바뀌어도 출처를 보존합니다.

Activity: `{activity_id,occurred_at,actor_type,actor_id,event_type,run_id,case_id,case_version,message}`. actor_type=Human/AI/Code/Workflow. 활동 로그는 UI의 재조회 때 중복 생성하지 않습니다.

## 오류 응답과 제약

통일된 구조:

```json
{"error":{"code":"CASE_VERSION_CONFLICT","message":"최신 검토 결과를 확인해 주세요.","details":{"expected_version":1,"latest_version":2},"retryable":false},"trace_id":"trace-example-001"}
```

| HTTP | code 예시 | 프론트 처리 |
|---|---|---|
| 400 | INVALID_INPUT | 입력 필드 오류 표시 |
| 401 / 403 | UNAUTHENTICATED / FORBIDDEN | 로그인/권한 안내 |
| 404 | NOT_FOUND | 자료 또는 결과 없음 안내 |
| 409 | CASE_VERSION_CONFLICT | 결정 미저장, 최신 결과 다시 조회 |
| 409 | CASE_BUSY / INVALID_STATE | 작업 중 또는 금지 동작 안내 |
| 413 / 415 | FILE_TOO_LARGE / UNSUPPORTED_FILE_TYPE | 해당 파일 오류 표시 |
| 422 | DATA_VALIDATION_FAILED | 원장/문서 검증 오류 안내 |
| 500 / 503 | INTERNAL_ERROR / SERVICE_UNAVAILABLE | trace_id와 재시도 가능 여부 표시 |

run Failed 응답의 업무 조회 자체는 200입니다. 내부 오류는 error에 기록합니다. 오류 응답에 API 키나 원문 전체·서버 경로를 넣지 않습니다.

Pending의 Approved 결정은 409 INVALID_STATE, Closed의 의견 승인·반려는 현재 UI 기준 409 INVALID_STATE. allowed_actions는 서버 규칙을 따르지만 서버도 재검증합니다. 재평가 실패 시 기존 v1의 결과를 v2인 것처럼 표시하지 않습니다.

## 파일 업로드·내보내기 세부사항

- 서버에서 파일 종류·허용 이름/경로·실제 형식 검증. `_강사용`, Ground_Truth, `~$` 잠금파일, 숨김파일은 제외하고 이유 반환. 클라이언트의 숨김/확장자 검사만 신뢰하지 않습니다.
- 배치 파일 업로드는 accepted/excluded/errors로 부분 결과를 표현합니다. body 자체가 너무 크면 413. 허용 용량·파일 수·파싱 시점은 팀이 정합니다.
- 자료 재평가는 같은 dataset에 파일을 먼저 업로드하고 반환된 file_id로 호출합니다. 추가 PDF는 Evidence, 수정 원장은 Screening부터 재개하는 현재 설계 제안이며 서버가 실제 변경 영향에 따라 결정합니다.
- content_url은 서버에서 접근 가능한 URL, 파일의 kind에 맞는 Content-Type 제공. 원본 Excel은 다운로드 가능해야 합니다. 원문 텍스트도 서버가 페이지별 제공.
- CSV는 UTF-8 BOM·헤더·따옴표 escape, JSON은 UTF-8. 금액은 원 단위 숫자. 서버는 CSV의 외부 입력 텍스트가 수식으로 실행되지 않도록 처리합니다.
- export는 `results`, `pending`, `failed`, `requests`를 포함합니다. pending을 제거하지 않고, 부분 실패가 있으면 원인도 포함합니다. 미검증 결과는 정상 결과로 확정하지 않습니다.
