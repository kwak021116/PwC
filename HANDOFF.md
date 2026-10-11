# To-Be 1·2 인계 — 3단계(Evidence Review) 이후 개발자용

To-Be 1(자료 정규화)과 2(Screening)는 완료됐습니다. 이 문서는 그 결과를 **어떻게 받아서 쓰는지**만 다룹니다. 각 단계에서 무슨 일이 일어나는지는 [PROCESS.md](PROCESS.md), 검증 결과와 설계 이력은 [README.md](README.md)에 있습니다.

## 1. 바로 쓰기

```python
from atech_review.handoff import load_stage12

s12 = load_stage12()            # 고정 스냅샷 3개 중 하나를 무작위로 (LLM 호출 0회, 약 0.2초)
s12 = load_stage12(pick=2)      # 2번 스냅샷 고정 — 디버깅할 때
s12 = load_stage12(seed=7)      # 같은 시드 = 같은 스냅샷 — 테스트를 재현할 때

s12.result.cases                # 3단계가 검토할 Case 목록 (우선순위 High → Low, 같은 우선순위는 금액 큰 순)
s12.data.sales                  # 정규화된 매출원장 (Code 계산용)
s12.data.expenses               # 정규화된 비용원장
s12.data.financials             # 재무요약
s12.source                      # "snapshot:run2" 등
```

## 2. 스냅샷과 캐시 — 매번 다시 돌리지 않기

To-Be 2는 AI를 쓰므로 실행할 때마다 입력 1.6만~3.2만 토큰이 들고, AI 가지치기 결과도 실행마다 다릅니다(원본 기준 Case 8~15건). 그래서 결과를 받는 방법을 세 가지로 나눴습니다.

| `source` | 무엇을 주나 | LLM | 언제 쓰나 |
|---|---|---|---|
| `"snapshot"` (기본) | 원본 데이터로 실제 실행한 결과 3개(`snapshots/stage12/raw/run1~3/`) 중 하나 | 0회 | 3단계 이후 개발 중 대부분 |
| `"cache"` | 현재 입력·설정·코드·모델 기준 결과. 같으면 재사용, 다르면 한 번 실행 | 0회 또는 1~2회 | 데이터를 바꾼 테스트 (5주차 Test 2·3 등) |
| `"run"` | 항상 새로 실행 | 1~2회 | 최종 시연, 1·2단계 코드를 고친 뒤 |

- **스냅샷은 실제 실행 결과입니다.** 정답을 써넣은 파일이 아닙니다. 다만 최종 시연과 제출 결과는 `source="run"` 또는 `uv run atech-review --refresh`로 실제로 돌려야 교수님 문서의 "실제 파일 분석" 요건에 맞습니다.
- 스냅샷을 만든 뒤 입력·설정·1·2단계 코드·모델이 바뀌었으면, 다시 실행하지 않고 바뀐 항목을 `s12.stale`에 담아 경고만 합니다.
- 원본이 아닌 데이터(`load_stage12("outputs/variants/v1_price")` 등)는 스냅샷이 없으면 자동으로 `"cache"` 방식이 됩니다.
- 스냅샷을 다시 만들려면 `uv run python -m atech_review.handoff --make-snapshots 3`을 실행합니다(실제 실행 3회, 약 6만 토큰).

**해시 캐시 키**(`cache/stage12/<키>/`)에 들어가는 것:
- 입력 Excel 3개
- `config/*.yaml`(settings, columns, checklist, tasks, agents)
- 1·2단계 코드(normalize, column_mapping, facts, analytics, claims, screening, llm)
- 모델명

`schema.py`·`main.py`와 3단계 이후 파일은 키에 넣지 않았습니다. 저장된 결과가 바뀐 schema와 맞지 않으면 그때만 다시 실행합니다.

## 3. 입력 (To-Be 1·2가 읽는 것)

| 입력 | 위치 |
|---|---|
| 매출원장, 비용원장, 재무요약 (Excel) | `data/raw/` (파일명은 `config/settings.yaml`의 `files`) |
| 결산일 | `config/settings.yaml`의 `closing_date: 2026-12-31` |
| OpenAI 키와 모델 | `.env` (`OPENAI_API_KEY`, `OPENAI_MODEL=gpt-4.1-mini`). 스냅샷·캐시를 쓸 때는 필요 없음 |

PDF 계약서·증빙은 읽지 않습니다. PDF는 3단계의 입력입니다.

## 4. 출력 1 — `s12.data` (To-Be 1, `NormalizedData`)

전표 1건(`Transaction`)의 필드:

| 필드 | 의미 |
|---|---|
| `txn_id` | 전표번호. 모든 단계에서 이 값으로 연결합니다 |
| `ledger` | `AR` 매출원장 / `AP` 비용원장 |
| `date`, `amount`, `memo` | 거래일, 공급가액(원), 비고·적요 |
| `counterparty_code`, `counterparty_name` | 거래처 |
| `country`, `is_foreign`, `item_name`, `quantity`, `unit_price`, `ship_date` | 매출원장 전용 |
| `account_code`, `account_name` | 비용원장 전용 |
| `source` | 원본 위치 `{file, sheet, row}` (Excel 행 번호, 1부터) |

`data.financials`는 재무요약의 항목별·월별 값이고, `data.reconciliation`은 원장과 재무요약의 대사 결과 17항목입니다(정상이면 모두 일치).

## 5. 출력 2 — `s12.result` (To-Be 2, `ScreeningResult`)

### `cases[]` — 3단계가 검토할 것

Case 하나 = **검토 관점 1개 × 거래처 1곳 × 확인할 전표들**입니다.

| 필드 | 의미 | 3단계에서 쓰는 법 |
|---|---|---|
| `case_id` | `SCR-<관점코드>-<거래처코드>` | Case 식별자 |
| `perspective` | 연말 고액매출 / 반복적인 유사비용 / 주요 고객 거래 / 신규 해외거래 | 어떤 쟁점으로 볼지 |
| `counterparty_code`, `counterparty_name`, `ledger` | 거래처, 원장 | PDF 파일과 연결할 때 (예: 파일명에 거래처명) |
| `txn_ids`, `transactions[]` | 확인할 전표와 주요 필드, 원장 출처 | 계약서·증빙의 날짜·금액과 대조 |
| `total_amount`, `period_from`, `period_to` | Code가 계산한 합계·기간 | 금액 비교 |
| `findings[]` | 걸린 분석 절차와 수치 (예: T2 결산 직전 7일 매출) | 선정 근거 |
| `facts` | Code 사실 점검 결과 (예: `A1: 거래한 달 1개월`) | 선정 근거 |
| `decided_by` | `Code`(원장으로 설명할 수 없는 사실로 확정) / `AI`(가지치기에서 남김) | |
| `selection_reason` | 넘긴 이유 한 줄 | 검토의견 작성 시 참고 |
| `docs_to_check` | 분석 절차별 표준 확인 자료 (예: 출고·인도 증빙, 계약서 인도조건) | 어떤 PDF를 찾을지. 실제 파일과 연결하는 일은 3단계 몫 |
| `review_priority` | High / Medium / Low | 처리 순서 |
| `judgment_failed`, `failure_reasons` | AI의 제외 근거가 검산을 통과하지 못해 남긴 Case | 일반 Case와 똑같이 검토 |

`cases[0]` 예시 (일부 생략):

```json
{
  "case_id": "SCR-MAJOR_CUST-B001",
  "perspective": "주요 고객 거래",
  "counterparty_name": "B전자㈜", "ledger": "AR",
  "txn_ids": ["AR-260111-001", "...", "AR-261208-012"],
  "transactions": [{"txn_id": "AR-260111-001", "date": "2026-01-11", "amount": 400000000,
                    "item_name": "Power Control Module", "ship_date": "2026-01-11", "memo": "정기 납품",
                    "source": {"file": "2026_매출원장.xlsx", "sheet": "매출원장", "row": 6}}],
  "total_amount": 5800000000,
  "findings": [{"technique": "T4 반복 패턴(매출)", "description": "... 12개월 중 12개월 거래 ..."}],
  "decided_by": "Code",
  "facts": {"A5": "단가 변동계수 0.0 (같은 표의 다른 거래처 중앙값 0.485의 0.00배)"},
  "docs_to_check": ["연간 공급계약서(단가·수량·할인 조건)", "단가 결정 근거"],
  "review_priority": "High"
}
```

### 그 밖의 필드

- `not_selected[]`: AI가 '확실히 정상'으로 제외한 관점 × 거래처와 근거. 원장 재계산 검산을 통과한 근거 사실만 남아 있습니다. 필요하면 다시 볼 수 있습니다.
- `stats`: 전표·거래처 수, 모집단 19, Code 확정 7, AI 가지치기 대상 12, Case 수 등.
- `diagnostics`: 분석 절차별 원장 단위 진단값 (매출·비용 증가율, 결산 직전 매출 비중, 벤포드 등).

## 6. 현재 결과 (원본 데이터 스냅샷 3개)

| 스냅샷 | Case | 거래처 | AI가 제외 | 검산 실패로 남김 |
|---|---|---|---|---|
| run1 | 11 | 10/29 | 8/12 | 1 |
| run2 | 15 | 12/29 | 4/12 | 2 |
| run3 | 12 | 9/29 | 7/12 | 1 |

모든 스냅샷에 공통으로 들어 있는 Code 확정 Case 7개입니다. 과제의 4개 Case가 모두 여기에 포함됩니다.

| 과제 Case | case_id | 넘어간 근거 | 3단계가 볼 자료 (제공 PDF) |
|---|---|---|---|
| 한성모빌리티 | `SCR-YE_SALE-C1031` | 결산 직전 매출(T2), 신규(T5), 거래한 달 1개월 | 공급계약서, 출고전표, 운송장, 검수확인서 |
| B전자 | `SCR-MAJOR_CUST-B001` | 정기 반복 매출(T4), 단가 변동 0 | 연간공급계약서 |
| 세광테크서비스 | `SCR-REPEAT_EXP-V301` | 비용 증가·12월 집중(T1), 유사 금액 반복(T4), 한 달에만 거래 | 유지보수계약서, 작업완료보고서 |
| C Global | `SCR-NEW_FOREIGN-F204`, `SCR-YE_SALE-F204` | 신규 해외(T5), 결산 직전(T2), 거래한 달 1개월 | Commercial Invoice, Packing List, B/L (계약서 없음) |
| (과제 외) Rhein Motion | `SCR-YE_SALE-F102` | 출고 간격이 평소와 다름 | 없음 |
| (과제 외) 한길로지스 | `SCR-REPEAT_EXP-V106` | 금액 변동 정도가 다른 거래처와 다름 | 없음 |

나머지(스냅샷마다 4~8건)는 AI가 남겼거나 검산 실패로 남은 Case입니다: 태성메카트로닉스·제이원테크 연말 매출(단가 차이), 테크메인터넌스(금액 +81.6%), 매출 상위 거래처(단가 차이), 동우모션 등. 스냅샷끼리 차이가 나므로, 3단계는 Case 수가 달라져도 동작하게 만들어야 합니다. 과제 외 Case에는 제공된 PDF가 없으므로 3단계에서 "자료 없음 → Pending → 추가자료 요청"으로 처리하면 됩니다.

## 7. 연결할 때 주의할 점

- **Risk·Evidence·Status·Action은 비어 있습니다.** 2단계의 범위가 아닙니다. 정상 거래를 종결(Closed)하는 것도 3단계 이후의 일입니다. 예를 들어 세광은 Screening에서 후보가 되고, 계약서·작업완료보고서로 정상 확인하는 흐름입니다.
- **같은 거래처의 Case가 여러 개일 수 있습니다** (C Global은 2개). 관점마다 쟁점이 다릅니다.
- **금액 계산은 `s12.data`로 하세요.** 예: B전자 연간 합계 = `sum(t.amount for t in s12.data.sales if t.counterparty_code == case.counterparty_code)`. 원장을 다시 읽을 필요가 없습니다.
- **기본(스냅샷)으로 쓰면 1·2단계 코드나 설정을 고쳐도 다시 실행되지 않습니다.** 대신 `s12.stale`에 바뀐 항목이 표시됩니다. `source="cache"`일 때만 바뀐 내용이 반영되어 한 번 다시 실행됩니다(약 2만 토큰).
- `snapshots/`와 `cache/`는 `.gitignore`에 없으므로 저장소를 공유하면 함께 전달됩니다. 팀원은 API 키 없이도 결과를 받을 수 있습니다.
