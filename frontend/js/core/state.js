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

  App.date = (v) => (v ? App.esc(v.slice(0, 10).replaceAll("-", ".")) : "—");

  App.preferencesKey = `atech.ui.v4:live:${App.config.apiBaseUrl}`;

  App.preferences = {};

  try {
    App.preferences = JSON.parse(localStorage.getItem(App.preferencesKey) || "{}");
  } catch {}

  App.state = {
    dataset: null,
    datasetId: App.preferences.datasetId || App.config.datasetId,
    run: null,
    runId: App.preferences.runId || null,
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

  App.ui.uploadRunId = App.preferences.uploadRunId || null;

  App.ui.wasReset = Boolean(App.preferences.wasReset); // "초기화"를 누른 브라우저는 빈 화면에서 시작

  App.ui.dashboardRun = null;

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
          datasetId: App.state.datasetId,
          runId: App.state.runId,
          jobs: App.state.jobs,
          uploadRunId: App.ui.uploadRunId,
          wasReset: App.ui.wasReset && !App.state.datasetId,
        }),
      );
    } catch {}
  };

  App.route = function route() {
    const [name = "upload", id] = location.hash.slice(1).split("/");
    return {
      name: name || "upload",
      id: id ? decodeURIComponent(id) : null,
    };
  };

  App.endpointRun = function endpointRun() {
    return App.route().name === "dashboard"
      ? App.ui.dashboardRun?.run_id
      : App.route().name === "case"
        ? App.state.detail?.run_id
        : App.state.runId;
  };

  App.activeRun = function activeRun() {
    return App.state.run && ["Queued", "Running"].includes(App.state.run.status);
  };

  App.has = function has(action) {
    return (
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

  App.evidenceLabels = {
    계약: "계약서",
    INV: "송장",
    PL: "포장명세서",
    "B/L": "선하증권",
  };

  App.ui.caseColumnAnchors = new Map();
})();
