// Shared application module: core/render.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.render = function render() {
    const r = App.route();
    const previousTrack = App.query(".workflow-panel .progress-track");
    const previousFill = previousTrack?.querySelector(".progress-fill");
    const trackWidth = previousTrack?.getBoundingClientRect().width || 0;
    const previousProgress =
      trackWidth && previousFill
        ? {
            runId: previousTrack.dataset.runId,
            percent: (previousFill.getBoundingClientRect().width / trackWidth) * 100,
          }
        : null;
    if (!App.state.loading)
      App.query("#main").classList.toggle(
        "workflow-upload",
        !App.state.loading &&
          r.name === "upload" &&
          App.state.run &&
          (["Queued", "Running", "Failed"].includes(App.state.run.status) ||
            (App.state.run.status === "Completed" && App.state.run.run_id === App.ui.uploadRunId)),
      );
    document
      .querySelectorAll("[data-nav]")
      .forEach((a) =>
        a.classList.toggle("active", a.dataset.nav === (r.name === "case" ? "cases" : r.name)),
      );
    App.query("#case-count").textContent = App.state.run?.counts?.case_count ?? 0;
    App.query("#request-count").textContent = App.state.requestTotal;
    App.query("#reset-demo").hidden = App.config.mode !== "mock";
    const loader = App.query("#page-loader");
    loader.classList.toggle("active", App.state.loading);
    loader.setAttribute("aria-hidden", String(!App.state.loading));
    if (App.state.loading) {
      App.query("#main").setAttribute("aria-busy", "true");
      return;
    }
    App.query("#main").removeAttribute("aria-busy");
    App.query("#main").classList.toggle(
      "completed-case-list",
      r.name === "cases" && App.state.run?.status === "Completed",
    );
    const content =
      r.name === "upload"
        ? App.uploadPage()
        : r.name === "dashboard"
          ? App.dashboard()
          : r.name === "cases"
            ? App.heading("결산검토 목록", "선택 실행의 계약·증빙 기반 검토 결과를 확인합니다.") +
              (App.state.run?.status === "Completed"
                ? App.summaryCounts() + App.caseTable()
                : App.noResults(
                    "완료된 검토 결과가 없습니다",
                    "결산검토 업로드에서 자료를 등록하고 진행 상태를 확인하세요.",
                    '<a href="#upload" class="original-link">결산검토 업로드 →</a>',
                  ))
            : r.name === "case"
              ? App.detail()
              : r.name === "documents"
                ? App.documents()
                : r.name === "requests"
                  ? App.requests()
                  : r.name === "activity"
                    ? App.activity()
                    : App.noResults("화면을 찾을 수 없습니다", "메뉴에서 화면을 선택하세요.");
    App.query("#main").innerHTML = (App.state.error ? App.errorBox(App.state.error) : "") + content;
    App.alignCaseColumns();
    const track = App.query(".workflow-panel .progress-track");
    const fill = track?.querySelector(".progress-fill");
    if (fill && previousProgress?.runId === track.dataset.runId) {
      const target = fill.style.width;
      fill.style.transition = "none";
      fill.style.width = `${previousProgress.percent}%`;
      // Commit the visible position before animating the updated server progress.
      void fill.offsetWidth;
      fill.style.transition = "";
      requestAnimationFrame(() => {
        if (fill.isConnected) fill.style.width = target;
      });
    }
  };
})();
