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

  // 파일 크기: 1,024 단위로 B · KB · MB (예: 840 B, 12 KB, 3.4 MB)
  App.fileSize = (bytes) => {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024).toLocaleString("ko-KR")} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  };

  App.date = (v) => (v ? App.esc(v.slice(0, 10).replaceAll("-", ".")) : "—");

  App.preferencesKey = `atech.ui.v5:live:${App.config.apiBaseUrl}`;

  App.preferences = {};

  try {
    App.preferences = JSON.parse(localStorage.getItem(App.preferencesKey) || "{}");
  } catch {}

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
    casePage: 1,
    filter: "",
    search: "",
    detail: null,
    latest: null,
    version: null,
    requests: [],
    requestTotal: 0,
    requestPage: 1,
    activity: [],
    ledgers: [],
    ledgerTotal: 0,
    ledgerPage: 1,
    ledgerType: "sales",
    manifest: null,
    job: null,
    jobs: App.preferences.jobs || [],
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

  App.ui.detailTab = "overview";

  App.ui.epoch = 0;

  App.ui.evidenceEpoch = 0;

  App.ui.pollTimer = undefined;

  App.ui.searchTimer = undefined;

  App.ui.toastTimer = undefined;

  App.ui.modalContext = null;

  App.ui.initialized = false;

  App.remember = function remember() {
    try {
      localStorage.setItem(
        App.preferencesKey,
        JSON.stringify({
          jobs: App.state.jobs,
        }),
      );
    } catch {}
  };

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
    if (run.graph_state === "Saved") return { index: 3, label: "완료", note: "" };
    return { index: 2, label: "검토 진행 중", note: "" };
  };

  App.stageText = function stageText(stage) {
    return (
      App.esc(stage.label) +
      (stage.note ? ` <small class="stage-note">· ${App.esc(stage.note)}</small>` : "")
    );
  };

  App.endpointRun = function endpointRun() {
    return App.route().name === "case" ? App.state.detail?.run_id : App.state.runId;
  };

  App.activeRun = function activeRun() {
    return App.state.run && ["Queued", "Running"].includes(App.state.run.status);
  };

  App.has = function has(action) {
    return (
      !App.viewingOldRun() &&
      App.state.detail?.allowed_actions?.includes(action) &&
      App.state.detail.processing_state !== "Reprocessing"
    );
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
    Approved: "승인",
    Rejected: "반려",
    NotRequired: "불필요",
    Reprocessing: "재검토 중",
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

  App.ui.caseColumnAnchors = new Map();
})();
