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
  // 요약: AI 검토 결과(검토 사유별 거래)와 검토 진행을 나눠 보인다 (4건 중 결정 불필요 1건은 남은 검토에서 뺌)
  assert.match(nodes.get("#main").innerHTML, /AI 검토 결과/);
  assert.match(nodes.get("#main").innerHTML, /AI 선별 거래 <small>[\d,]+건 · 검토 사유별/);
  assert.match(nodes.get("#main").innerHTML, /전체의\s+[\d.]+%/);
  assert.doesNotMatch(nodes.get("#main").innerHTML, /이상 없음|회계사 결정과 상관없이/);
  assert.match(nodes.get("#main").innerHTML, /검토 진행/);
  assert.match(nodes.get("#main").innerHTML, /검토할 3건 중/);
  assert.match(nodes.get("#main").innerHTML, /월별 거래/); // 원장 달별 매출·비용 + AI 선별 거래 수
  assert.match(nodes.get("#main").innerHTML, /flow-sales/);
  assert.match(nodes.get("#main").innerHTML, /AI 선별/);
  assert.match(nodes.get("#main").innerHTML, /거래처 집중도/);
  assert.match(nodes.get("#main").innerHTML, /상위 \d+곳이 매출의/);
  assert.doesNotMatch(nodes.get("#main").innerHTML, /flag-cell/); // 전체 목록은 결산검토 목록 탭에만 (요약엔 조정 후보만)
  assert.match(nodes.get("#project-card").innerHTML, /결산일 \d{4}\.\d{2}\.\d{2}/);
  assert.doesNotMatch(nodes.get("#project-card").innerHTML, /검토 진행 중/); // 상태는 요약 제목 아래에만
  for (const [tab, expected] of [
    ["/cases", "B전자"],
    ["/documents", "입력 자료"],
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
  // 색 플래그: 맨 앞 칸에서 고르면 그 행에 붙고 고르기 창은 닫힌다
  App.ui.flagMenu = review.case_id;
  App.render();
  assert.match(nodes.get("#main").innerHTML, /class="flag-menu"/);
  await App.setFlag(review.case_id, "red");
  assert.equal(App.ui.flagMenu, null);
  assert.match(nodes.get("#main").innerHTML, /flag-cell flagged/);
  assert.equal((await App.api.getCase(App.state.runId, review.case_id)).flag, "red");
  await App.setFlag(review.case_id, null);
  // 회계사 단계: 기본 목록은 할 일. 요청을 보내면 자료 대기로 빠지고, 자료를 받으면 돌아온다
  const inTodo = () => App.state.cases.some((c) => c.case_id === review.case_id);
  assert.equal(App.state.filter, "Todo");
  assert(inTodo());
  const sent = await App.api.createRequest({
    run_id: App.state.runId,
    case_id: review.case_id,
    expected_case_version: review.case_version,
    required_items: ["검수확인서"],
    reason: "확인",
  });
  await App.api.recordSent(sent.request_id, { sent_at: new Date().toISOString(), note: "" });
  await App.loadPage({ navigation: true });
  assert.equal(inTodo(), false);
  assert.equal((await App.api.getCase(App.state.runId, review.case_id)).stage, "Waiting");
  context.location.hash = project + "/requests";
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /자료 대기 · \d+일/);
  assert.equal(App.state.requestWaiting, 1); // 사이드바 숫자: 자료 대기 중인 요청
  assert.match(nodes.get("#main").innerHTML, /data-received=/);
  await App.api.markReceived(App.state.runId, review.case_id);
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /<strong>받음<\/strong>/);
  context.location.hash = project + "/cases";
  await App.loadPage({ navigation: true });
  assert(inTodo());
  // 정렬: 서버가 쪽을 나누기 전에 정렬, 행은 상세로 열림
  App.ui.caseSort = { key: "amount", desc: true };
  await App.loadPage({ navigation: true });
  const amounts = App.state.cases.map((c) => c.transaction_amount_krw);
  assert.equal(amounts.join(), [...amounts].sort((a, b) => b - a).join());
  assert.match(nodes.get("#main").innerHTML, /aria-sort="descending"/);
  assert.match(nodes.get("#main").innerHTML, /<tr data-case=/);
  // 기본 정렬: 검토 사유순(조정 후보부터), 머리글에 화살표로 보인다
  App.ui.caseSort = { key: "reason", desc: true };
  await App.loadPage({ navigation: true });
  assert.equal(App.state.cases[0].reason, "Adjust");
  assert.match(
    nodes.get("#main").innerHTML,
    /aria-sort="descending"\s*>\s*<button class="sort-button" data-case-sort="reason">\s*검토 사유<span aria-hidden="true"\s*> ↓/,
  );
  assert.doesNotMatch(nodes.get("#main").innerHTML, /위험도/);
  await App.showCase(review.case_id);
  assert.equal(context.location.hash, project + "/case/" + encodeURIComponent(review.case_id));
  await App.loadPage({ navigation: true });
  assert.equal(App.state.error, null);
  // 결론·작업(AI 의견·후속조치 + 회계사 메모·조정 금액)은 탭 밖, 탭은 근거만. 기본 탭은 금액 산정
  assert.match(nodes.get("#main").innerHTML, /후속조치/);
  assert.match(nodes.get("#main").innerHTML, /<h2>금액 산정<\/h2>/);
  assert.doesNotMatch(nodes.get("#main").innerHTML, /검증 결과/);
  App.ui.detailTab = "process";
  App.render();
  assert.match(nodes.get("#main").innerHTML, /판단 근거/);
  assert.match(nodes.get("#main").innerHTML, /검증 결과/);
  assert.match(nodes.get("#main").innerHTML, /후속조치/);
  App.ui.detailTab = "calc";
  App.render();
  // AI 검토의견은 고정, 회계사는 메모·조정 금액만. 버튼은 추가자료 요청·검토 완료 둘
  assert.match(nodes.get("#main").innerHTML, /id="reviewer-memo"/);
  assert.doesNotMatch(nodes.get("#main").innerHTML, /다르게 판단|data-action="reject"/);
  App.ui.reviewDraft = { [review.case_id]: { memo: "회계사 메모", amount: 0 } };
  await App.saveReview();
  const saved = await App.api.getCase(App.state.runId, review.case_id);
  assert.equal(saved.reviewer_memo, "회계사 메모");
  assert.equal(saved.reviewer_adjustment_krw, 0);
  assert.equal(saved.review_opinion, review.review_opinion);
  App.ui.caseLedgerPage = 9; // 다른 Case에서 남은 쪽 번호여도 원장 거래가 빈 표가 되지 않는다
  App.ui.detailTab = "ledger";
  App.render();
  assert.doesNotMatch(nodes.get("#main").innerHTML, /원장 데이터가 없습니다/);
  assert.match(
    nodes.get("#main").innerHTML,
    /data-ledger-sort="date">\s*거래일<span aria-hidden="true"\s*>\s*↑/,
  );
  const ledgerAmounts = (rows) => rows.map((r) => r.amount_krw);
  const sorted = App.sortLedger(App.state.detail.transactions, { key: "amount", desc: true });
  const got = ledgerAmounts(sorted).join(","); // 금액 큰 것부터
  assert.equal(got, [...ledgerAmounts(sorted)].sort((a, b) => b - a).join(",")); // 금액 큰 것부터
  for (const tab of ["calc", "process", "ledger", "evidence", "history"]) {
    App.ui.detailTab = tab;
    App.render();
    assert(nodes.get("#main").innerHTML.length > 0);
  }
  assert.doesNotMatch(nodes.get("#main").innerHTML, /close-review/); // 상세는 탭 제목 줄이 없어 검토 마감도 없음
  // 검토 마감: 본문 오른쪽 위 고정 자리 (어느 탭에서나). 남은 검토가 있으면 잠기고 서버도 거부. 저장은 마감 때
  context.location.hash = project + "/documents";
  await App.loadPage({ navigation: true });
  const closeBox = () => nodes.get("#main").innerHTML;
  assert.doesNotMatch(nodes.get("#main").innerHTML, /<span>남은 검토/);
  assert.match(closeBox(), /data-action="close-review"[^>]*disabled/);
  await assert.rejects(App.api.closeRun(App.state.runId));
  context.window.ATECH_MOCK_API.approveAll(App.state.runId);
  await App.loadPage({ background: true }); // 결정 뒤처럼 실행·Case를 다시 읽는다
  assert.equal(App.state.run.graph_state, "WaitingHuman");
  assert.doesNotMatch(closeBox(), /data-action="close-review"[^>]*disabled/);
  assert.equal((await App.api.closeRun(App.state.runId)).graph_state, "Saved");
  await App.loadPage({ background: true });
  assert.doesNotMatch(closeBox(), /close-review/);
  context.location.hash = project;
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /완료 · /);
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
  // 최신 실행이 실패하면 결과 탭은 잠기고 탭 밖 진행 화면으로 옮겨진다
  context.window.ATECH_MOCK_API.simulateRunFailure(App.state.runs[0].run_id);
  context.location.hash = project + "/cases";
  await App.loadPage({ navigation: true });
  assert.equal(context.location.hash, project + "/run");
  await App.loadPage({ navigation: true });
  assert.match(nodes.get("#main").innerHTML, /검토 실행/);
  assert.equal(App.runLocked(), true);
  App.stopPoll();
  console.log(
    "PASS: split script order, project list, new project, empty tabs, sample workflow, completed tabs, case flags, detail tabs, old run",
  );
})().catch((error) => {
  App.stopPoll();
  console.error(error);
  process.exitCode = 1;
});
