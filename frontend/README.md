# 프론트엔드 개발 안내

> **지금은 백엔드와 연결되어 있지 않습니다.** 구버전 웹 서버(`/api/v1`)는 지웠고, 새 파이프라인을 완성한 뒤 새 결과 형식으로 다시 연결합니다.

화면 실행에 npm 설치나 빌드는 필요하지 않습니다. 목업 모드는 제공하지 않습니다.

## 어디를 수정하나요?

| 대상 | 파일 |
| --- | --- |
| 화면 골격·스크립트 순서 | `index.html` |
| 클릭·폼 등 이벤트, 최초 실행 | `app.js` |
| 공통 상태·주소·저장/복원 | `js/core/state.js` |
| 공통 제목·표·모달·상태 표시 | `js/core/ui.js` |
| 데이터 조회·진행 상태 polling | `js/core/data.js` |
| 승인·반려·재평가·요청 작업 | `js/core/actions.js` |
| 현재 경로의 화면 갱신 | `js/core/render.js` |
| 업로드 | `js/pages/upload.js` |
| 대시보드 | `js/pages/dashboard.js` |
| Case 목록·상세 | `js/pages/cases.js`, `case-detail.js` |
| 자료·요청·이력 | `js/pages/documents.js`, `requests.js`, `activity.js` |
| API 주소·모드·인증 옵션 | `config.js` |
| 서버 요청과 오류 처리 | `api.js` |
| 자동 테스트용 데이터·HTTP 응답 | `tests/fixtures/` |
| 로고 | `assets/images/` |

`styles.css`는 실제 스타일 파일을 순서대로 불러옵니다.

| 스타일 영역 | `css/` 파일 |
| --- | --- |
| 기본·레이아웃 | `base.css`, `layout.css` |
| 공통 컴포넌트·검토 요소·모달 | `components.css`, `review-components.css`, `dialog.css` |
| 반응형·테마 | `responsive.css`, `theme.css` |
| 업무 화면·Case 상세·후속 보정 | `workspace.css`, `case-detail.css`, `refinements.css` |

원본 Excel·PDF는 업로드 API로 등록하고 서버가 반환한 URL로 조회합니다. 원본은 `outputs/ui/files/`에 보존하며 Git에서 제외합니다. 로고만 `assets/images/`에 포함합니다.

## 코드 연결 방식

스크립트는 `index.html`의 `defer` 순서대로 로드됩니다. 각 파일은 `window.ATECH_APP`을 통해 공통 기능을 공유합니다. 서버 응답은 `App.state`, 화면·실행 관련 상태는 `App.ui`에 있습니다. 화면 함수는 `js/pages/`, 공통 작업은 `js/core/`에서 수정합니다.

새 파일을 만들면 `index.html`에 스크립트를 추가하세요. 공통 상태는 화면 함수보다 먼저, 이벤트 진입 파일 `app.js`는 마지막에 로드해야 합니다. CSS import 순서는 뒤쪽 규칙의 우선순위에 영향을 줍니다. 모듈 분할 과정에서 기존 적용 순서를 유지했으므로 순서 변경 시 관련 화면을 확인하세요.

화면은 `api.js`의 HTTP 요청으로 데이터를 조회합니다. `tests/fixtures/`는 자동 테스트에만 사용하며 브라우저에서 로드하거나 서버에서 제공하지 않습니다. DTO·상태값을 바꿀 때는 실행 서버의 `/docs`와 백엔드 구현을 함께 확인하세요.

## 주요 화면 동작

- 등록 → 자동 실행 → 업로드 화면에서 진척도 확인 → 사용자 버튼으로 목록 이동 순서입니다.
- 대시보드와 목록은 완료된 실행 결과를 표시합니다.
- 조회·필터 변경은 기존 화면을 유지하면서 응답을 반영합니다. 오래된 요청 응답이 최신 필터 결과를 덮어쓰지 않게 처리합니다.
- 상세는 검토 요약 / 원장 거래 / 근거자료 / 검토 기록으로 구성합니다. 원장은 근거자료 탭에서 제외합니다.
- 버튼은 서버의 `allowed_actions`를 따릅니다. 승인 자체가 검토 완료를 뜻하지 않습니다.
- 요청 페이지는 초안과 외부 발송 사실만 기록합니다.

## 검증과 코드 정리

프로젝트 루트에서 실행합니다.

```sh
npm ci
npm run test:frontend
npm run format:check
```

`npm run format`은 JavaScript·HTML·CSS를 Prettier로 정리합니다. 테스트 파일의 역할은 다음과 같습니다.

| 테스트 | 범위 |
| --- | --- |
| `tests/api.test.cjs` | HTTP 요청 계약, 오류·버전·업무 상태 |
| `tests/ui-loading.test.cjs` | 느린 요청·연속 필터·업로드 중 화면 유지 |
| `tests/app-modules.test.cjs` | 스크립트 연결, 최초/완료 화면과 상세 탭 |

실제 분석 엔진은 루트 백엔드에 연결되어 있습니다. 자동 테스트는 외부 LLM 호출 없이 테스트 응답으로 화면 흐름을 검증합니다.
