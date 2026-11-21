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
    const routeOnly = navigation && App.ui.initialized;
    let loadingTimer;
    if (routeOnly) {
      document
        .querySelectorAll("[data-nav]")
        .forEach((a) =>
          a.classList.toggle(
            "active",
            a.dataset.nav === (App.route().name === "case" ? "cases" : App.route().name),
          ),
        );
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
        const linked = new URLSearchParams(location.search).get("run");
        if (linked) {
          // ?run=<실행 id> 링크: 그 실행을 연다 (다른 브라우저에서 시작한 실행을 함께 보기)
          history.replaceState(null, "", location.pathname + location.hash);
          const run = await App.api.getRun(linked);
          if (token !== App.ui.epoch) return;
          Object.assign(App.state, { datasetId: run.dataset_id, runId: run.run_id });
          App.ui.uploadRunId = run.run_id;
          App.ui.wasReset = false;
          App.remember();
        }
        if (!App.state.datasetId && !App.ui.wasReset) {
          // 기억된 자료가 없으면 서버의 가장 최근 실행을 연다 (다른 브라우저에서 올린 실행). "초기화" 뒤에는 하지 않음
          const latest = (await App.api.listRuns(null)).items?.[0];
          if (token !== App.ui.epoch) return;
          if (latest) App.state.datasetId = latest.dataset_id;
        }
        const dataset = App.state.datasetId ? await App.api.getDataset(App.state.datasetId) : null;
        if (token !== App.ui.epoch) return;
        App.state.dataset = dataset;
        if (App.state.datasetId) {
          const runs = await App.api.listRuns(App.state.datasetId);
          if (token !== App.ui.epoch) return;
          App.state.runs = runs.items;
          if (App.route().name === "upload" && App.ui.uploadRunId)
            App.state.runId = App.ui.uploadRunId;
          if (!App.state.runId || !App.state.runs.some((r) => r.run_id === App.state.runId))
            App.state.runId = App.state.runs[0]?.run_id || null;
          App.state.run = App.state.runId ? await App.api.getRun(App.state.runId) : null;
        } else {
          App.state.runs = [];
          App.state.runId = null;
          App.state.run = null;
        }
        if (token !== App.ui.epoch) return;
        const completed =
          App.state.run?.status === "Completed"
            ? App.state.run
            : App.state.runs.find((r) => r.status === "Completed");
        App.ui.dashboardRun = completed ? await App.api.getRun(completed.run_id) : null;
        if (token !== App.ui.epoch) return;
      }
      if (
        routeOnly &&
        App.route().name === "upload" &&
        App.ui.uploadRunId &&
        App.state.runId !== App.ui.uploadRunId
      ) {
        const run = await App.api.getRun(App.ui.uploadRunId);
        if (token !== App.ui.epoch) return;
        App.state.runId = App.ui.uploadRunId;
        App.state.run = run;
      }
      await App.loadRouteData(token, routeOnly);
      if (token !== App.ui.epoch) return;
      clearTimeout(loadingTimer);
      App.state.loading = false;
      App.ui.initialized = true;
      App.query("#main").removeAttribute("aria-busy");
      App.remember();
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
    }
    if (
      (r.name === "dashboard" && App.ui.dashboardRun) ||
      (r.name === "cases" && App.state.run?.status === "Completed")
    ) {
      const cs = await App.api.listCases(
        r.name === "dashboard" ? App.ui.dashboardRun.run_id : App.state.runId,
        {
          status: App.state.filter,
          q: App.state.search,
          page: App.state.casePage,
        },
      );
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
      const c = await App.api.getCase(App.state.runId, r.id, App.state.version);
      const latest = App.state.version ? await App.api.getCase(App.state.runId, r.id) : c;
      if (token !== App.ui.epoch) return;
      App.state.detail = c;
      App.state.latest = latest;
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
    if (r.name === "case") {
      const matching = App.state.jobs.find(
        (j) => j.run_id === App.state.runId && j.case_id === r.id,
      );
      App.state.job = matching ? await App.api.getJob(matching.job_id) : null;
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

  App.schedulePoll = function schedulePoll() {
    App.stopPoll();
    if (App.activeRun() || App.state.jobs.length)
      App.ui.pollTimer = setTimeout(App.poll, App.config.pollIntervalMs);
  };

  App.poll = async function poll() {
    if (document.hidden) {
      App.schedulePoll();
      return;
    }
    const token = App.ui.epoch;
    try {
      if (App.activeRun()) {
        const r = await App.api.getRun(App.state.runId);
        if (token !== App.ui.epoch) return;
        App.state.run = r;
        if (r.status === "Completed") {
          await App.loadPage({
            background: true,
          });
          return;
        }
      }
      for (const tracked of [...App.state.jobs]) {
        const j = await App.api.getJob(tracked.job_id);
        if (token !== App.ui.epoch) return;
        if (App.route().name === "case" && App.route().id === j.case_id) App.state.job = j;
        if (["Completed", "Failed"].includes(j.status)) {
          App.state.jobs = App.state.jobs.filter((x) => x.job_id !== j.job_id);
          App.remember();
          if (j.status === "Completed") App.toast("재평가가 완료되었습니다.");
          else App.toast(j.error?.message || "재평가 실패 · 이전 결과를 유지합니다.");
          App.state.version = null;
          await App.loadPage({
            background: true,
          });
          if (j.status === "Failed" && App.route().name === "case") {
            App.state.job = j;
            App.render();
          }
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
