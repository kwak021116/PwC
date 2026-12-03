// Shared application module: core/state.js
(() => {
  "use strict";
  const App = (window.ATECH_APP = {});
  App.ui = {};

  App.api = window.ATECH_API;

  App.config = window.ATECH_CONFIG;

  App.query = (s) => document.querySelector(s);

  App.esc = (v) =>
    String(v ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );

  App.money = (v) => (v === null || v === undefined ? "미산정" : Number(v).toLocaleString("ko-KR"));
  App.adjustmentText = (c) => {
    if (c.processing_state === "Rework") return "통제 보완 필요";
    if (c.processing_state === "Failed") return "검토 실패";
    if (c.normal) return "없음"; // 2번이 이상 없다고 본 계약 (조정 후보 없음)
    if (c.status === "Closed" && c.human_decision === "NotRequired") return "정상 종결";
    return App.money(c.adjustment_amount_krw);
  };

  // 파일 크기: 1,024 단위로 B · KB · MB (예: 840 B, 12 KB, 3.4 MB)
  App.fileSize = (bytes) => {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024).toLocaleString("ko-KR")} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  };

  App.date = (v) => (v ? App.esc(v.slice(0, 10).replaceAll("-", ".")) : "—");

  App.state = {
    projects: [],
    settings: null,
    dataset: null,
    datasetId: null, // 주소의 프로젝트
    run: null,
    runId: null, // 주소의 회차 (없으면 최신)
    runs: [],
    cases: [],
    caseTotal: 0,
    summaryCases: [], // 요약 집계용: 그 실행의 Case 전체 (정상 종결 제외)
    normalCases: [], // 정상 종결 계약 (2번이 이상 없다고 본 계약)
    summaryRequests: [], // 요약 집계용: 그 실행의 추가자료 요청 전체
    summaryMonthly: [], // 요약 월별 거래: 원장 달별 매출·비용
    summaryCustomers: [], // 요약 거래처 집중도: 원장 거래처별 합계
    casePage: 1,
    filter: "Todo", // 결산검토 목록 기본: 미결
    search: "",
    detail: null,
    requests: [],
    requestTotal: 0,
    requestWaiting: 0, // 사이드바 숫자: 자료 대기 중인 요청
    requestPage: 1,
    activity: [],
    ledgers: [],
    ledgerTotal: 0,
    ledgerPage: 1,
    ledgerType: "sales",
    manifest: null,
    files: [],
    selectedDoc: 0,
    previewPage: 1,
    pageText: "",
    pageError: null,
    loading: true,
    error: null,
    busy: false,
  };

  App.ui.loadedKey = null; // 불러 둔 프로젝트·회차 (같으면 탭 이동만 다시 그림)

  App.ui.detailTab = "calc";

  App.ui.epoch = 0;

  App.ui.evidenceEpoch = 0;

  App.ui.pollTimer = undefined;

  App.ui.searchTimer = undefined;

  App.ui.toastTimer = undefined;

  App.ui.modalContext = null;

  App.ui.initialized = false;

  // 주소: #projects · #new · #p/<프로젝트>[~<회차>]/<탭>[/<Case>]. 주소만으로 화면이 정해진다.
  App.route = function route() {
    const [head = "", target, tab = "overview", id] = location.hash.slice(1).split("/");
    if (head !== "p" || !target) return { name: head === "new" ? "new" : "projects" };
    const [project, run] = target.split("~").map(decodeURIComponent);
    return {
      name: tab,
      project,
      run: run || null,
      id: id ? decodeURIComponent(id) : null,
    };
  };

  // 지금 프로젝트·회차 안의 탭 주소. run을 주지 않으면 지금 보는 회차를 유지한다.
  App.link = function link(tab = "overview", id = null, run = App.route().run) {
    const r = App.route(),
      project = encodeURIComponent(r.project || App.state.datasetId),
      target = run ? `${project}~${encodeURIComponent(run)}` : project;
    return `#p/${target}${tab === "overview" && !id ? "" : "/" + tab}${id ? "/" + encodeURIComponent(id) : ""}`;
  };

  App.latestRunId = function latestRunId() {
    return App.state.runs[0]?.run_id || null;
  };

  // 최신이 아닌 회차를 보는 중 (결정 버튼을 막고 위에 띠를 보인다)
  App.viewingOldRun = function viewingOldRun() {
    return Boolean(App.state.runId && App.state.runId !== App.latestRunId());
  };

  // 프로젝트 진행 단계 (실행 기준). 실패는 단계로 두지 않고 자료 등록으로 되돌리며 메모만 붙인다
  App.projectStage = function projectStage(run) {
    if (!run || run.status === "Failed")
      return { index: 0, label: "자료 등록", note: run ? "다시 시작 필요" : "" };
    if (run.status !== "Completed") return { index: 1, label: "AI 분석 중", note: "" };
    if (["Saving", "Saved"].includes(run.graph_state)) return { index: 3, label: "완료", note: "" };
    return { index: 2, label: "검토 진행 중", note: "" };
  };

  // 화면은 1초마다 다시 그려진다. 새로 만든 회전 원이 12시부터 다시 돌지 않도록
  // 지금 시각만큼 애니메이션을 앞당겨(음수 지연) 이전 원의 각도에서 이어 돌게 한다
  App.SPIN_MS = 1400;
  App.spinPhase = () => `animation-delay:-${Date.now() % App.SPIN_MS}ms`;
  App.spinner = (className = "spinner-inline") =>
    `<span class="${className}" style="${App.spinPhase()}" aria-hidden="true"></span>`;

  // 단계 글자. 분석 중이면 회전 원을 붙인다 (사이드바 이름표는 빼고)
  App.stageText = function stageText(stage, spinner = true) {
    return (
      (spinner && stage.index === 1 ? App.spinner() : "") +
      App.esc(stage.label) +
      (stage.note ? ` <small class="stage-note">· ${App.esc(stage.note)}</small>` : "")
    );
  };

  // 최신 실행이 진행 중이거나 실패하면 결과 탭은 잠그고 진행 화면을 보인다
  App.runLocked = function runLocked() {
    return Boolean(
      App.state.run &&
        !App.viewingOldRun() &&
        ["Queued", "Running", "Failed"].includes(App.state.run.status),
    );
  };

  App.endpointRun = function endpointRun() {
    return App.route().name === "case" ? App.state.detail?.run_id : App.state.runId;
  };

  App.activeRun = function activeRun() {
    return App.state.run && ["Queued", "Running"].includes(App.state.run.status);
  };

  App.has = function has(action) {
    return !App.viewingOldRun() && App.state.detail?.allowed_actions?.includes(action);
  };

  App.statusLabels = {
    High: "높음",
    Medium: "보통",
    Low: "낮음",
    "Not Assessed": "미판단",
    Sufficient: "충분",
    Insufficient: "부족",
    Review: "검토 필요",
    Failed: "검토 실패",
    Pending: "판단 보류",
    Closed: "검토 완료",
    Awaiting: "대기",
    Approved: "검토 완료",
    Rejected: "다르게 판단",
    NotRequired: "불필요",
  };

  // 회계사 쪽 Case 단계 (AI 값과 따로): docs/회계사-검토-흐름.md
  App.stageLabels = { Todo: "미결", Waiting: "자료 대기", Done: "완료" };

  // 검토 사유: Case가 목록에 오른 이유 (서버 review_reason). 목록 열과 요약 분류가 같은 말을 쓴다. 앞이 우선
  App.reasonLabels = {
    Adjust: "조정 후보",
    Judge: "판단 필요",
    Data: "자료 필요",
    Link: "연결 확인",
    Normal: "정상 종결",
  };

  App.runStatusLabels = {
    Queued: "대기",
    Running: "진행 중",
    Completed: "완료",
    Failed: "실패",
  };

  App.evidenceLabels = {
    계약: "계약서",
    INV: "송장",
    PL: "포장명세서",
    "B/L": "선하증권",
  };
})();
