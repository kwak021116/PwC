const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");

function loadModule(file, context) {
  const uiNames = ["epoch", "initialized", "loadedKey", "newProject", "newProjectId"];
  const App = {
    ...context,
    state: context.s,
    config: context.cfg,
    api: context.API,
    query: context.$,
    ui: Object.fromEntries(uiNames.map((key) => [key, context[key]])),
    activeRun: () => false,
  };
  context.window = { ATECH_APP: App };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../", file), "utf8"), context);
  for (const [key, value] of Object.entries(App)) {
    if (typeof value === "function") context[key] = value;
  }
  for (const key of uiNames) {
    Object.defineProperty(context, key, {
      get: () => App.ui[key],
      set: (value) => (App.ui[key] = value),
    });
  }
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function checkRefreshes() {
  let renders = 0;
  let requestNumber = 0;
  let page = "cases";
  const context = {
    epoch: 0,
    initialized: true,
    loadedKey: "dataset-1~",
    s: {
      datasetId: "dataset-1",
      runId: "run-1",
      run: { status: "Completed" },
      requestPage: 1,
      casePage: 1,
      filter: "",
      search: "",
      loading: false,
    },
    setTimeout,
    clearTimeout,
    document: { querySelectorAll: () => [] },
    $: () => ({ setAttribute() {}, removeAttribute() {} }),
    route: () => ({ name: page, project: "dataset-1", run: null }),
    markNav() {},
    runLocked: () => false,
    stopPoll() {},
    schedulePoll() {},
    render: () => {
      assert.equal(context.s.loading, false);
      renders++;
    },
    API: {
      async listCases(id, params) {
        // 검토 마감 버튼용 전체 Case 읽기 (page_size 100)는 필터 순서 검사와 따로 센다
        if (params?.page_size === 100) return { items: [], total: 0 };
        const number = ++requestNumber;
        await wait(number === 1 ? 240 : 10);
        return { items: [{ case_id: String(number) }], total: 1 };
      },
      async getDataset() {
        return { dataset_id: "dataset-1" };
      },
      async listRuns() {
        return { items: [{ run_id: "run-1", status: "Completed" }] };
      },
      async getRun() {
        return { run_id: "run-1", status: "Completed" };
      },
      async listRequests() {
        return { items: [], total: 0 };
      },
    },
  };
  loadModule("js/core/data.js", context);

  const first = context.loadPage({ navigation: true, background: true });
  await wait(190);
  assert.equal(renders, 0, "slow filter requests must retain the current table");
  context.s.filter = "Pending";
  await context.loadPage({ navigation: true, background: true });
  await first;
  assert.equal(
    context.s.cases[0].case_id,
    "2",
    "an old filter response must not overwrite the latest one",
  );
  assert.equal(renders, 1);

  page = "overview";
  await context.loadPage({ navigation: true, background: true });
  await context.loadPage({ background: true });
  assert.equal(context.s.loading, false);
  assert.equal(context.s.runId, "run-1", "a project address without a run opens the latest run");
  console.log(
    "PASS: slow filters, stale responses, overview filters, background refresh without loading screens",
  );
}

async function checkUpload() {
  const events = [];
  const button = { textContent: "자료 등록" };
  const form = {
    "#project-client": { value: "A테크" },
    "#project-closing": { value: "2026-12-31" },
  };
  const context = {
    s: { busy: false, files: [{ name: "ledger.xlsx" }], datasetId: null },
    cfg: { clientName: "A테크", closingDate: "2026-12-31" },
    newProject: null,
    newProjectId: null,
    location: { hash: "#new" },
    route: () => ({ name: "new" }),
    closingDateWarning: () => "",
    $: (selector) => form[selector] || button,
    toast: () => events.push("toast"),
    modal: () => events.push("report"),
    API: {
      async createDataset() {
        events.push("dataset");
        return { dataset_id: "dataset-1" };
      },
      async uploadFiles() {
        events.push("upload");
        return { accepted: [{}], excluded: [], errors: [] };
      },
      async getDataset() {
        events.push("read");
        return { closing_date: "2026-12-31" };
      },
      async createManifest() {
        events.push("manifest");
        return { manifest_id: "manifest-1" };
      },
      async startRun() {
        events.push("run");
        return { run_id: "run-1", status: "Running" };
      },
      newKey: () => "key",
    },
    async mutation(work) {
      events.push("begin");
      await work();
      events.push("refresh");
      context.s.datasetId = null; // 새 프로젝트 화면을 다시 불러오면 보던 프로젝트가 비워진다
      return true;
    },
  };
  loadModule("js/pages/upload.js", context);
  await context.registerFiles();
  assert.deepEqual(events, [
    "begin",
    "dataset",
    "upload",
    "read",
    "manifest",
    "run",
    "refresh",
    "toast",
  ]);
  assert.equal(context.location.hash, "#p/dataset-1/run", "a new project opens its run screen");
  console.log(
    "PASS: new project registration and workflow start share one update, then open the run screen",
  );
}

function checkLoadingOverlay() {
  const classes = new Set();
  const loader = {
    classList: {
      toggle(name, active) {
        active ? classes.add(name) : classes.delete(name);
      },
    },
    setAttribute() {},
  };
  const main = {
    innerHTML: "previous-page",
    classList: { toggle() {} },
    setAttribute() {},
    removeAttribute() {},
  };
  const text = { textContent: "", hidden: false };
  const context = {
    s: { loading: true, run: null, requestTotal: 0, error: null },
    cfg: { mode: "mock" },
    route: () => ({ name: "test-page" }),
    document: { querySelectorAll: () => [] },
    $: (selector) =>
      selector === "#main"
        ? main
        : selector === "#page-loader"
          ? loader
          : selector.includes("progress-track")
            ? null
            : text,
    noResults: () => "restored-page",
    viewingOldRun: () => false,
  };
  loadModule("js/core/render.js", context);
  context.render();
  assert.equal(main.innerHTML, "previous-page", "loading must not render the empty upload page");
  assert(classes.has("active"));
  context.s.loading = false;
  context.render();
  assert.equal(main.innerHTML, "restored-page");
  assert(!classes.has("active"));
  console.log("PASS: loading overlay retains the current view and disappears after restoration");
}

(async () => {
  checkLoadingOverlay();
  await checkRefreshes();
  await checkUpload();
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
