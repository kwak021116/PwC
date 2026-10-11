# 통합 구조와 실행 방법

이 폴더는 원본 세 폴더를 수정하지 않고 필요한 코드를 복사해 연결한 작업본입니다.

## 단계 번호

프로젝트 자료에는 단계 번호와 Agent 번호가 별도로 쓰입니다.

| 흐름 | 원본 | 통합본에서 하는 일 |
|---|---|---|
| To-Be 1·2 | `준태` | Excel 정규화, 대사, Screening Case 생성 |
| To-Be 3 | `시은님` | CrewAI Evidence Review, 원문·누락자료 확인 |
| To-Be 4 | `시은님` | Python Code 계산 및 상태 기록 |
| Agent03 / To-Be 5 | `창훈` | 회계 검토 의견 초안 작성 |
| Agent04 / To-Be 6 | `창훈` | 초안·근거·산식·상태 통제 검토 |

To-Be 3·4의 JSON과 Agent03/04 입력은 형태가 다릅니다. `atech_review.integration_handoff`가 Case ID를 기준으로 `agent34.v2` 입력으로 변환하며, 근거 파일·페이지·인용, Stage 3의 필수 requirement와 출처 Evidence ID, 계산 상태, 원천 전표 ID를 유지합니다. v1 입력도 읽을 수 있지만, 필수 requirement가 없는 충분 판정은 Control Review에서 통과하지 않습니다. 파라미터가 빠지거나 계산이 실패하면 성공으로 바꾸지 않고 실패·보류 상태를 전달합니다.

## 빠른 시작

Python 3.12와 `uv`가 필요합니다.

```powershell
uv sync
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# .env가 없거나 키가 만료된 경우 본인 OPENAI_API_KEY 설정
```

To-Be 1·2 스냅샷을 불러와 To-Be 3·4를 실행하고, Case별 Agent03/04 handoff JSON을 만듭니다.

```powershell
uv run atech-full-review --source snapshot --pick 2
```

이 명령은 Stage 3의 CrewAI LLM을 호출할 수 있습니다. Stage 1·2는 기본값으로 스냅샷을 읽어 다시 호출하지 않습니다. 새 전체 실행은 명시적으로 `--source run`을 사용합니다.

생성된 run 폴더의 `handoffs/` 아래에 Case별 JSON이 있습니다. 이미 만들어진 1~4단계 결과 폴더에서 handoff만 만들 때는 다음을 씁니다.

```powershell
uv run atech-prepare-handoffs outputs/runs/20261011-stage34-live-final
```

화면에서 1~6단계를 한 번에 실행하려면 아래 서버 하나만 실행합니다. `원본 자료에서 1~6단계 전체 실행`이 기본 선택이며, `data/raw/`와 `.env`를 사용합니다. 완료까지 브라우저 화면에서 단계와 Case별 진행 상태를 확인할 수 있습니다.

```powershell
# 통합본 폴더에서 실행
& .\.venv\Scripts\python.exe -m changhoon_review.server
```

브라우저에서 `http://127.0.0.1:8000`을 열고 `전체 프로세스 시작`을 누릅니다. 1·2단계 스냅샷을 재사용하는 선택지도 있습니다. 전체 실행은 여러 LLM 호출을 하므로 비용이 발생할 수 있습니다. 별도의 정적 파일 서버는 실행하지 않습니다. 기존 handoff JSON 하나만 검토하는 Agent03/04 패널도 아래에 유지합니다.

## 폴더와 설정

- `src/atech_review/`: To-Be 1~4와 통합 실행·handoff 어댑터
- `src/changhoon_review/`: Agent03/04, 로컬 API, 승인 기록
- `config/agents.yaml`, `config/tasks.yaml`: 준태 To-Be 1·2 설정
- `config/evidence_*.yaml`: 시은님 To-Be 3 설정
- `config/agent34/`: 창훈 Agent03/04 전용 설정. 공통 설정 파일과 이름 충돌을 피합니다.
- `data/raw/`: 원본 Excel/PDF. 변경하지 않습니다.
- `outputs/runs/`: 실행 결과와 생성된 handoff JSON
- `Atech_backend_handoff_v0.1/Atech_backend_handoff/frontend/`: 기존 화면과 Agent API 브리지

현재 통합본의 `.env`에는 `준태/.env`에서 가져온 키가 있어 Stage 3 및 Agent03/04 LLM 실행에 사용됩니다. `.env`는 비밀정보이므로 공유하거나 저장소에 커밋하지 않습니다. API는 `127.0.0.1`에만 바인딩됩니다.

## 현재 확인 범위와 미해결 사항

- 기존 1~4단계 결과 `20261011-stage34-live-final`로 handoff 생성을 연결합니다.
- Stage 4 B전자 계산은 현재 `Failed`입니다. 이 상태는 통합 과정에서 유지되어 Agent04의 계산 게이트를 통과하지 못합니다.
- Agent04 사전 통제에는 Stage 3의 비율 추출값과 원문 인용에 있는 퍼센트가 다른 경우를 잡는 결정론 검사가 포함됩니다. 예를 들어 인용은 `3%`인데 구조화된 값은 `0.30`이면 통과하지 않습니다.
- Stage 4의 연간 리베이트 계산이 Case에 없는 전표를 내보내면 어댑터는 입력을 임의 확장하지 않고 오류를 냅니다. 원천 거래 범위를 포함하도록 앞 단계 계약을 합의해야 합니다.
- Frontend의 대시보드/기존 4개 Case와 그 동작은 데모 목업입니다. 새 `전체 프로세스 시작` 버튼은 서버의 `data/raw/`를 대상으로 실제 1~6단계를 실행합니다. 브라우저에서 임의 폴더를 업로드하는 기능은 아직 연결되지 않았습니다.
- LLM에 실제 거래·계약자료를 보낼 수 있으므로, 시연 전에 사용할 입력과 API 키를 확인합니다. 통합본 생성 과정에서는 외부 LLM을 호출하지 않았습니다.
