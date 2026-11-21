// Load the exact browser script order, then exercise every page with the real mock API.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const base = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(base, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script[^>]+src="([^"]+)"/g)].map((match) => match[1]);
const nodes = new Map();
function element() {
  const classes = new Set();
  return {
    innerHTML: "",
    textContent: "",
    hidden: false,
    open: false,
    style: {},
    value: "",
    classList: {
      toggle(name, active) {
        active ? classes.add(name) : classes.delete(name);
      },
      add(name) {
        classes.add(name);
      },
      remove(name) {
        classes.delete(name);
      },
    },
    setAttribute() {},
    removeAttribute() {},
    addEventListener() {},
    querySelectorAll: () => [],
    showModal() {
      this.open = true;
    },
    close() {
      this.open = false;
    },
  };
}
const document = {
  hidden: false,
  querySelector(selector) {
    if (!selector.startsWith("#")) return null;
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  },
  querySelectorAll: () => [],
  addEventListener() {},
};
const storage = new Map();
const context = {
  window: { addEventListener() {}, scrollTo() {} },
  document,
  localStorage: {
    getItem: (key) => storage.get(key) || null,
    setItem: (key, value) => storage.set(key, value),
  },
  location: { hash: "", origin: "http://frontend.local" },
  URL,
  URLSearchParams,
  FormData,
  Blob,
  File,
  AbortController,
  crypto: require("node:crypto").webcrypto,
  setTimeout,
  clearTimeout,
  requestAnimationFrame: (callback) => setTimeout(callback, 0),
  console,
};
vm.createContext(context);
for (const script of scripts) {
  vm.runInContext(fs.readFileSync(path.join(base, script), "utf8"), context, { filename: script });
  if (script === "config.js") {
    context.window.ATECH_CONFIG = {
      ...context.window.ATECH_CONFIG,
      mode: "live",
      mockLatencyMs: 0,
      mockRunDurationMs: 0,
      mockJobDurationMs: 0,
      pollIntervalMs: 10,
    };
    for (const fixture of ["mock-data.js", "mock-api.js"]) {
      vm.runInContext(fs.readFileSync(path.join(__dirname, "fixtures", fixture), "utf8"), context);
    }
    require("./fixtures/fetch-adapter.cjs")(context);
  }
}
const App = context.window.ATECH_APP;
(async () => {
  for (let i = 0; i < 50 && !App.ui.initialized; i++) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  assert(App.ui.initialized);
  // 첫 화면은 프로젝트 목록
  assert.match(nodes.get("#main").innerHTML, /프로젝트 목록/);
  assert.equal(nodes.get("#nav-project").hidden, true);
  context.location.hash = "#new";
  await App.loadPage({ navigation: true });
  assert.equal(App.state.error, null);
  assert.match(nodes.get("#main").innerHTML, /고객사명/);
  // 실행 전 프로젝트: 탭마다 회차가 없다는 안내
  const project = "#p/dataset-example-001";
  for (const tab of ["/cases", "/documents", "/requests"]) {
    context.location.hash = project + tab;
    await App.loadPage({ navigation: true });
    assert.equal(App.state.error, null, tab);
    assert.match(nodes.get("#main").innerHTML, /아직 실행한 검토가 없습니다/);
  }
  assert.equal(nodes.get("#nav-project").hidden, false);
  context.location.hash = project;
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /아직 등록된 자료가 없습니다|등록 자료/);
  await App.mutation(async () => {
    App.state.dataset = await App.api.getDataset(App.state.datasetId);
    await App.createUploadedRun();
  });
  assert.equal(App.state.error, null);
  assert.equal(App.state.run.status, "Completed");
  assert.equal(App.state.run.counts.case_count, 4);
  assert.match(nodes.get("#main").innerHTML, /검토 진행 중 · /);
  assert.match(nodes.get("#main").innerHTML, /재무요약 기준 월별 매출/);
  assert.match(nodes.get("#project-card").innerHTML, /검토 진행 중/);
  for (const [tab, expected] of [
    ["/cases", "B전자"],
    ["/documents", "입력 자료 목록"],
    ["/requests", "필요 자료"],
    ["/activity", "실행"],
  ]) {
    context.location.hash = project + tab;
    await App.loadPage({ navigation: true });
    assert.equal(App.state.error, null, tab);
    assert.match(nodes.get("#main").innerHTML, new RegExp(expected));
  }
  // 프로젝트 목록에 진행 단계가 보이고, 보관하면 보관함으로, 꺼내면 업무함으로 옮겨진다
  context.location.hash = "#projects";
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /검토 진행 중/);
  // 행을 고르면 옮기기 버튼이 나타나고, 옮기면 선택이 비워진다
  App.ui.selectedProjects.add("dataset-example-001");
  App.render();
  assert.match(nodes.get("#main").innerHTML, /보관함으로 옮기기 \(1\)/);
  await App.moveProjects([...App.ui.selectedProjects], true);
  assert.equal(App.ui.selectedProjects.size, 0);
  assert.match(nodes.get("#main").innerHTML, /업무함에 프로젝트가 없습니다/);
  App.ui.projectTab = "archive";
  App.ui.selectedProjects.add("dataset-example-001");
  App.render();
  assert.match(nodes.get("#main").innerHTML, /업무함으로 꺼내기 \(1\)/);
  await App.moveProjects([...App.ui.selectedProjects], false);
  assert.match(nodes.get("#main").innerHTML, /보관한 프로젝트가 없습니다/);
  App.ui.projectTab = "inbox";
  context.location.hash = project + "/cases";
  await App.loadPage({ navigation: true });
  const cases = await App.api.listCases(App.state.runId, {});
  const review = cases.items.find((item) => item.status === "Review");
  await App.showCase(review.case_id);
  assert.equal(context.location.hash, project + "/case/" + encodeURIComponent(review.case_id));
  await App.loadPage({ navigation: true });
  assert.equal(App.state.error, null);
  assert.match(nodes.get("#main").innerHTML, /계산 근거/);
  for (const tab of ["ledger", "evidence", "history"]) {
    App.ui.detailTab = tab;
    App.render();
    assert(nodes.get("#main").innerHTML.length > 0);
  }
  // 두 번째 회차가 생기면 첫 회차는 이전 회차: 띠가 보이고 결정 버튼을 막는다
  await App.mutation(async () => {
    await App.api.uploadFiles(App.state.datasetId, [new File(["x"], "추가계약.pdf")]);
    App.state.dataset = await App.api.getDataset(App.state.datasetId);
    await App.createUploadedRun();
  });
  const first = App.state.runs.at(-1).run_id;
  context.location.hash = `${project}~${first}/case/${encodeURIComponent(review.case_id)}`;
  await App.loadPage({ navigation: true });
  assert.equal(App.state.error, null);
  assert.equal(App.viewingOldRun(), true);
  assert.match(nodes.get("#main").innerHTML, /이전 실행을 보고 있습니다/);
  assert.equal(App.has("Approve"), false);
  App.stopPoll();
  console.log(
    "PASS: split script order, project list, new project, empty tabs, sample workflow, completed tabs, detail tabs, old run",
  );
})().catch((error) => {
  App.stopPoll();
  console.error(error);
  process.exitCode = 1;
});
