// Shared application module: core/render.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  // 사이드바: 목록 단계 메뉴와 프로젝트 안 메뉴 중 하나만 보인다
  App.markNav = function markNav() {
    const r = App.route(),
      current = r.name === "case" ? "cases" : r.name;
    App.query("#nav-home").hidden = Boolean(r.project);
    App.query("#nav-project").hidden = !r.project;
    document.querySelectorAll("[data-nav]").forEach((a) => {
      if (r.project && a.dataset.tab) a.setAttribute("href", App.link(a.dataset.tab));
      a.classList.toggle("active", a.dataset.nav === current);
    });
  };

  App.projectCard = function projectCard() {
    const d = App.state.dataset,
      run = App.state.run;
    if (!d) return "";
    return /* HTML */ `<strong>${App.esc(d.client_name)}</strong
      ><small>${App.date(d.closing_date)} 결산</small
      ><small>${App.stageText(App.projectStage(App.state.runs[0] || run))}</small>`;
  };

  App.oldRunBanner = function oldRunBanner() {
    if (!App.viewingOldRun()) return "";
    const tab = App.route().name === "case" ? "cases" : App.route().name;
    return /* HTML */ `<div class="notice info old-run">
      <strong>이전 실행을 보고 있습니다.</strong>
      ${App.esc(App.runDateTime(App.state.run?.started_at, " 시작"))} · 결정은 최신 실행에서 합니다.
      <a class="original-link" href="${App.link(tab, null, null)}">최신 실행으로 →</a>
    </div>`;
  };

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
          r.name === "overview" &&
          App.state.run &&
          ["Queued", "Running", "Failed"].includes(App.state.run.status),
      );
    App.markNav();
    App.query("#project-card").innerHTML = App.projectCard();
    App.query("#case-count").textContent = App.state.run?.counts?.case_count ?? 0;
    App.query("#request-count").textContent = App.state.requestTotal;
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
      r.name === "projects"
        ? App.projectsPage()
        : r.name === "new"
          ? App.newProjectPage()
          : r.name === "overview"
            ? App.overview()
            : r.name === "cases"
              ? App.heading("결산검토 목록", "선택 실행의 계약·증빙 기반 검토 결과를 확인합니다.") +
                (App.state.run?.status === "Completed"
                  ? App.summaryCounts() + App.caseTable()
                  : App.notReady())
              : r.name === "case"
                ? App.detail()
                : r.name === "documents"
                  ? App.documents()
                  : r.name === "requests"
                    ? App.requests()
                    : r.name === "activity"
                      ? App.activity()
                      : App.noResults("화면을 찾을 수 없습니다", "메뉴에서 화면을 선택하세요.");
    App.query("#main").innerHTML =
      (App.state.error ? App.errorBox(App.state.error) : "") + App.oldRunBanner() + content;
    App.alignCaseColumns();
    if (r.name === "new") App.renderStaged();
    const all = App.query("#select-all-projects");
    if (all)
      all.indeterminate = Boolean(App.query("[data-select-project]:checked")) && !all.checked;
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
