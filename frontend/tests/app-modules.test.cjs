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
  assert.match(nodes.get("#main").innerHTML, /아직 등록된 자료가 없습니다/);
  for (const page of ["cases", "dashboard", "documents", "requests"]) {
    context.location.hash = "#" + page;
    await App.loadPage({ navigation: true });
    assert.equal(App.state.error, null, page);
    assert.match(nodes.get("#main").innerHTML, /완료된 검토 결과가 없습니다/);
  }
  context.location.hash = "#upload";
  App.state.datasetId = "dataset-example-001";
  await App.mutation(async () => {
    App.state.dataset = await App.api.getDataset(App.state.datasetId);
    await App.createUploadedRun();
  });
  assert.equal(App.state.error, null);
  assert.equal(App.state.run.status, "Completed");
  assert.equal(App.state.run.counts.case_count, 4);
  assert.match(nodes.get("#main").innerHTML, /검토 워크플로 실행/);
  for (const [page, expected] of [
    ["cases", "B전자"],
    ["dashboard", "재무요약 기준 월별 매출"],
    ["documents", "입력 자료 목록"],
    ["requests", "필요 자료"],
    ["activity", "실행"],
  ]) {
    context.location.hash = "#" + page;
    await App.loadPage({ navigation: true });
    assert.equal(App.state.error, null, page);
    assert.match(nodes.get("#main").innerHTML, new RegExp(expected));
  }
  const cases = await App.api.listCases(App.state.runId, {});
  const review = cases.items.find((item) => item.status === "Review");
  await App.showCase(review.case_id);
  context.location.hash = "#case/" + encodeURIComponent(review.case_id);
  await App.loadPage({ navigation: true });
  assert.equal(App.state.error, null);
  assert.match(nodes.get("#main").innerHTML, /계산 근거/);
  for (const tab of ["ledger", "evidence", "history"]) {
    App.ui.detailTab = tab;
    App.render();
    assert(nodes.get("#main").innerHTML.length > 0);
  }
  App.stopPoll();
  console.log(
    "PASS: split script order, empty pages, sample workflow, completed pages, all detail tabs",
  );
})().catch((error) => {
  App.stopPoll();
  console.error(error);
  process.exitCode = 1;
});
