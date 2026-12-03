// Shared application module: core/data.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.stopPoll = function stopPoll() {
    clearTimeout(App.ui.pollTimer);
  };

  App.loadPage = async function loadPage({ navigation = false, background = false } = {}) {
    const token = ++App.ui.epoch;
    App.stopPoll();
    App.state.error = null;
    const r = App.route(),
      key = r.project ? `${r.project}~${r.run || ""}` : r.name;
    const routeOnly = navigation && App.ui.initialized && key === App.ui.loadedKey;
    let loadingTimer;
    if (routeOnly) {
      App.markNav();
      if (!background) {
        App.query("#main").setAttribute("aria-busy", "true");
        loadingTimer = setTimeout(() => {
          if (token === App.ui.epoch) {
            App.state.loading = true;
            App.render();
          }
        }, 180);
      }
    } else if (!background || !App.ui.initialized) {
      App.state.loading = true;
      App.render();
    }
    try {
      if (!routeOnly) {
        if (r.project) {
          // 프로젝트 안: 자료 묶음, 회차 목록, 보는 회차 (주소에 없으면 최신)
          const [dataset, runs] = await Promise.all([
            App.api.getDataset(r.project),
            App.api.listRuns(r.project),
          ]);
          if (token !== App.ui.epoch) return;
          if (App.state.datasetId !== r.project) {
            Object.assign(App.state, { filter: "Todo", search: "", casePage: 1, requestPage: 1 });
            Object.assign(App.state, { ledgerPage: 1 });
          }
          Object.assign(App.state, { dataset, datasetId: r.project, runs: runs.items });
          App.state.runId = r.run || runs.items[0]?.run_id || null;
          App.state.run = App.state.runId ? await App.api.getRun(App.state.runId) : null;
        } else {
          Object.assign(App.state, { dataset: null, datasetId: null, runs: [] });
          Object.assign(App.state, { runId: null, run: null });
          if (r.name === "projects") {
            const projects = await App.api.listDatasets();
            if (token !== App.ui.epoch) return;
            App.state.projects = projects.items;
          }
          if (r.name === "new" && !App.state.settings) {
            App.state.settings = await App.api.getSettings();
          }
        }
        if (token !== App.ui.epoch) return;
        App.ui.loadedKey = key;
      }
      if (r.project) {
        const target = App.runLocked()
          ? r.name !== "run" && App.link("run")
          : r.name === "run" && App.link("overview");
        if (target) {
          // 진행 화면은 탭 밖의 화면: 실행 중엔 그리로, 끝나면 요약으로 옮긴다
          if (location.replace) location.replace(target);
          else location.hash = target;
          return;
        }
      }
      await App.loadRouteData(token, routeOnly);
      if (token !== App.ui.epoch) return;
      clearTimeout(loadingTimer);
      App.state.loading = false;
      App.ui.initialized = true;
      App.query("#main").removeAttribute("aria-busy");
      App.render();
      App.schedulePoll();
    } catch (e) {
      if (token !== App.ui.epoch) return;
      App.state.loading = false;
      App.state.error = e;
      App.query("#main").removeAttribute("aria-busy");
      App.render();
    } finally {
      clearTimeout(loadingTimer);
    }
  };

  App.loadRouteData = async function loadRouteData(token, routeOnly = false) {
    const r = App.route();
    if (!r.project) return;
    if (!routeOnly || r.name === "requests") {
      const req = App.state.datasetId
        ? await App.api.listRequests(App.state.datasetId, App.state.requestPage)
        : {
            items: [],
            total: 0,
          };
      if (token !== App.ui.epoch) return;
      if (r.name === "requests") {
        const targets = new Map();
        await Promise.all(
          req.items.map(async (request) => {
            const key = `${request.run_id}:${request.case_id}:${request.case_version}`;
            if (!targets.has(key)) {
              targets.set(
                key,
                App.api.getCase(request.run_id, request.case_id, request.case_version),
              );
            }
            try {
              const target = await targets.get(key);
              request.customer_name = target.customer_name;
              request.issue = target.issue;
            } catch {
              // Keep the saved request usable if its target can no longer be retrieved.
            }
          }),
        );
        if (token !== App.ui.epoch) return;
      }
      App.state.requests = req.items;
      App.state.requestTotal = req.total;
      App.state.requestWaiting = req.waiting ?? req.items.filter((x) => x.status === "Sent").length;
    }
    // 요약 집계와 검토 마감 버튼(모든 탭)이 쓰는 그 실행의 Case · 요청 전체.
    // 같은 실행에서 탭만 옮길 때(routeOnly)는 이미 읽은 것을 쓴다
    const summaryFresh = routeOnly && App.ui.summaryRunId === App.state.runId;
    if (App.state.run?.status === "Completed" && !summaryFresh) {
      const all = [];
      for (let page = 1; ; page++) {
        const cs = await App.api.listCases(App.state.runId, { page, page_size: 100 });
        if (token !== App.ui.epoch) return;
        all.push(...cs.items);
        if (!cs.items.length || all.length >= cs.total) break;
      }
      // 정상 종결 계약(2번이 이상 없다고 본 계약)은 요약 집계(AI 선별·검토 진행)에 넣지 않고 따로 둔다
      App.state.summaryCases = all.filter((x) => x.reason !== "Normal");
      App.state.normalCases = all.filter((x) => x.reason === "Normal");
      const requests = [];
      for (let page = 1; ; page++) {
        const req = await App.api.listRequests(App.state.datasetId, page);
        if (token !== App.ui.epoch) return;
        requests.push(...req.items);
        if (!req.items.length || requests.length >= req.total) break;
      }
      App.state.summaryRequests = requests.filter((x) => x.run_id === App.state.runId);
      App.ui.summaryRunId = App.state.runId;
    }
    if (
      r.name === "overview" &&
      App.state.run?.status === "Completed" &&
      App.ui.monthlyRunId !== App.state.runId
    ) {
      // 원장 집계(월별 거래 · 거래처 집중도)는 실행마다 고정이라 실행이 바뀔 때만 읽는다
      const monthly = await App.api.getMonthly(App.state.runId);
      if (token !== App.ui.epoch) return;
      App.state.summaryMonthly = monthly.items;
      const customers = await App.api.getCustomers(App.state.runId);
      if (token !== App.ui.epoch) return;
      App.state.summaryCustomers = customers.items;
      App.ui.monthlyRunId = App.state.runId;
    }
    if (r.name === "cases" && App.state.run?.status === "Completed") {
      const cs = await App.api.listCases(App.state.runId, {
        stage: App.state.filter,
        sort: App.ui.caseSort?.key || undefined,
        desc: App.ui.caseSort?.key ? App.ui.caseSort.desc : undefined,
        q: App.state.search,
        page: App.state.casePage,
      });
      if (token !== App.ui.epoch) return;
      App.state.cases = cs.items;
      App.state.caseTotal = cs.total;
    }
    if (r.name === "case") {
      if (!App.state.runId)
        throw new App.api.ApiError(404, {
          error: {
            message: "실행 결과를 먼저 선택하세요.",
            code: "NOT_FOUND",
          },
        });
      const c = await App.api.getCase(App.state.runId, r.id);
      if (token !== App.ui.epoch) return;
      App.state.detail = c;
      App.state.selectedDoc = Math.min(
        App.state.selectedDoc,
        Math.max(0, App.evidenceDocuments(c).length - 1),
      );
      await App.loadEvidence(token);
    }
    if (r.name === "documents") {
      const led = App.state.datasetId
        ? await App.api.getLedgers(App.state.datasetId, App.state.ledgerType, App.state.ledgerPage)
        : {
            items: [],
            total: 0,
          };
      if (token !== App.ui.epoch) return;
      App.state.ledgers = led.items;
      App.state.ledgerTotal = led.total;
    }
    if (r.name === "activity") {
      const logs = App.state.runId
        ? await App.api.activity(App.state.runId)
        : {
            items: [],
          };
      if (token !== App.ui.epoch) return;
      App.state.activity = logs.items;
    }
  };

  App.loadEvidence = async function loadEvidence(token = App.ui.epoch) {
    const request = ++App.ui.evidenceEpoch,
      doc = App.evidenceDocuments(App.state.detail)[App.state.selectedDoc];
    App.state.pageText = "";
    App.state.pageError = null;
    if (!doc?.page_count) return;
    try {
      const page = await App.api.getPage(doc.file_id, App.state.previewPage);
      if (token === App.ui.epoch && request === App.ui.evidenceEpoch)
        App.state.pageText = page.text;
    } catch (e) {
      if (token === App.ui.epoch && request === App.ui.evidenceEpoch)
        App.state.pageError = e.message;
    }
  };

  // 프로젝트 목록에 진행 중인 회차가 있으면 목록도 갱신한다
  App.runningProject = function runningProject() {
    return (
      App.route().name === "projects" &&
      App.state.projects.some((p) => ["Queued", "Running"].includes(p.latest_run?.status))
    );
  };

  // 검토 마감 뒤 그래프가 결과를 저장하는 중 (끝나면 Saved): 그동안도 실행을 다시 읽는다
  App.savingRun = () => App.state.run?.graph_state === "Saving" && !App.viewingOldRun?.();
  App.schedulePoll = function schedulePoll() {
    App.stopPoll();
    if (App.activeRun() || App.savingRun() || App.runningProject())
      App.ui.pollTimer = setTimeout(App.poll, App.config.pollIntervalMs);
  };

  App.poll = async function poll() {
    if (document.hidden) {
      App.schedulePoll();
      return;
    }
    const token = App.ui.epoch;
    try {
      if (App.runningProject()) {
        const projects = await App.api.listDatasets();
        if (token !== App.ui.epoch) return;
        App.state.projects = projects.items;
      }
      if (App.activeRun() || App.savingRun()) {
        const r = await App.api.getRun(App.state.runId);
        if (token !== App.ui.epoch) return;
        App.state.run = r;
        if (r.status === "Completed" && r.graph_state !== "Saving") {
          await App.loadPage({
            background: true,
          });
          return;
        }
      }
      if (App.route().name === "activity" && App.state.runId) {
        const logs = await App.api.activity(App.state.runId);
        if (token !== App.ui.epoch) return;
        App.state.activity = logs.items;
      }
      App.render();
      App.schedulePoll();
    } catch (e) {
      if (token !== App.ui.epoch) return;
      App.state.error = e;
      App.render();
      App.stopPoll();
    }
  };
})();
