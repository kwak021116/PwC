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
    const locked = r.project && App.runLocked();
    document.querySelectorAll("[data-nav]").forEach((a) => {
      if (r.project && a.dataset.tab) a.setAttribute("href", App.link(a.dataset.tab));
      a.classList.toggle("active", a.dataset.nav === current);
      // 실행 중·실패엔 탭을 모두 흐리게 잠근다
      const off = Boolean(locked && a.dataset.tab);
      a.classList.toggle("disabled", off);
      if (off) a.setAttribute("aria-disabled", "true");
      else a.removeAttribute("aria-disabled");
    });
  };

  // 사이드바 이름표: 이 프로젝트가 무엇인지만 (고객사 · 결산일). 진행 상태는 요약 제목 아래에 있다
  App.projectCard = function projectCard() {
    const d = App.state.dataset;
    if (!d) return "";
    // 긴 이름은 두 줄에서 줄임표, 전체는 마우스를 올리면 (title)
    return /* HTML */ `<strong title="${App.esc(d.client_name)}">${App.esc(d.client_name)}</strong
      ><small>결산일 ${App.date(d.closing_date)}</small>`;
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
    App.markNav();
    App.query("#project-card").innerHTML = App.projectCard();
    App.query("#case-count").textContent = App.state.run?.counts?.case_count ?? 0;
    App.query("#request-count").textContent = App.state.requestWaiting;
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
            : r.name === "run"
              ? App.runView()
              : r.name === "cases"
                ? App.heading(
                    "결산검토 목록",
                    "선택 실행의 계약·증빙 기반 검토 결과를 확인합니다.",
                  ) +
                  (App.state.run?.status === "Completed"
                    ? App.caseTable() // 표만 (건수 요약은 요약 탭)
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
    // 검토 마감: 어느 탭의 것도 아닌 회차 전체의 일이라 모든 탭의 같은 자리(본문 오른쪽 위).
    // Case 상세는 탭 제목 줄이 없는 하위 화면이라 뺀다
    const close =
      r.project && !["run", "case"].includes(r.name) && App.state.run?.status === "Completed"
        ? App.closeButton()
        : "";
    App.query("#main").innerHTML =
      (close ? `<div class="main-close">${close}</div>` : "") +
      (App.state.error ? App.errorBox(App.state.error) : "") +
      App.oldRunBanner() +
      content;
    if (r.name === "new") App.renderStaged();
    const all = App.query("#select-all-projects");
    if (all)
      all.indeterminate = Boolean(App.query("[data-select-project]:checked")) && !all.checked;
    if (App.query(".workflow-panel .progress-fill")) App.tickProgress?.();
  };
})();
