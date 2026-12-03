// Shared application module: pages/projects.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.projectStatus = function projectStatus(p) {
    return App.stageText(App.projectStage(p.latest_run));
  };

  // 목록 탭: 업무함과 보관함. 진행 단계와 무관하게 회계사가 직접 옮긴다
  App.ui.projectTab = "inbox";

  // 목록에서 고른 프로젝트 (탭을 바꾸거나 옮기면 비운다)
  App.ui.selectedProjects = new Set();

  // 표 정렬: 열 이름을 누르면 그 열로, 다시 누르면 반대 방향. 기본은 마지막 작업 최신순
  App.ui.projectSort = { key: "updated", desc: true };

  App.projectColumns = [
    ["client", "고객사", (p) => p.client_name],
    ["closing", "결산일", (p) => p.closing_date],
    ["status", "진행 단계", (p) => App.projectStage(p.latest_run).index],
    ["review", "검토 필요", (p) => App.projectReviewCount(p) ?? -1],
    ["files", "자료", (p) => p.file_count],
    ["updated", "마지막 작업", (p) => p.updated_at || ""],
  ];

  App.projectReviewCount = function projectReviewCount(p) {
    const run = p.latest_run;
    return run?.status === "Completed"
      ? (run.counts?.review ?? 0) + (run.counts?.pending ?? 0)
      : null;
  };

  App.sortedProjects = function sortedProjects() {
    const { key, desc } = App.ui.projectSort,
      value = App.projectColumns.find(([k]) => k === key)[2];
    const archived = App.ui.projectTab === "archive";
    return App.state.projects
      .filter((p) => Boolean(p.archived) === archived)
      .sort((a, b) => {
        const x = value(a),
          y = value(b),
          order = typeof x === "number" ? x - y : String(x).localeCompare(String(y), "ko");
        return desc ? -order : order;
      });
  };

  App.projectsPage = function projectsPage() {
    const projects = App.sortedProjects(),
      sort = App.ui.projectSort,
      archived = App.state.projects.filter((p) => p.archived).length,
      selected = projects.filter((p) => App.ui.selectedProjects.has(p.dataset_id)),
      toArchive = App.ui.projectTab !== "archive";
    return (
      App.heading("프로젝트 목록", "고객사·결산일별 검토 프로젝트를 확인하고 이어서 작업합니다.") +
      (App.state.projects.length
        ? /* HTML */ `<section class="panel project-list-panel">
            <div class="toolbar">
              <div class="filters">
                ${[
                  ["inbox", "업무함", App.state.projects.length - archived],
                  ["archive", "보관함", archived],
                ]
                  .map(
                    ([value, label, count]) =>
                      /* HTML */ `<button
                        class="filter ${App.ui.projectTab === value ? "active" : ""}"
                        data-project-tab="${value}"
                      >
                        ${label} ${count}
                      </button>`,
                  )
                  .join("")}
              </div>
              ${selected.length
                ? /* HTML */ `<div class="actions">
                    <button class="danger" data-action="delete-projects">
                      삭제하기 (${selected.length})
                    </button>
                    <button data-move-selected="${toArchive}">
                      ${toArchive ? "보관함으로 옮기기" : "업무함으로 꺼내기"} (${selected.length})
                    </button>
                  </div>`
                : ""}
            </div>
            <div class="table-wrap">
              <table class="project-table ${selected.length ? "has-selection" : ""}">
                <thead>
                  <tr>
                    <th class="select-cell">
                      <input
                        type="checkbox"
                        id="select-all-projects"
                        aria-label="전체 선택"
                        ${projects.length && selected.length === projects.length ? "checked" : ""}
                      />
                    </th>
                    ${App.projectColumns
                      .map(
                        ([key, label]) =>
                          /* HTML */ `<th
                            aria-sort="${sort.key === key
                              ? sort.desc
                                ? "descending"
                                : "ascending"
                              : "none"}"
                          >
                            <button class="sort-button" data-sort="${key}">
                              ${label}<span aria-hidden="true"
                                >${sort.key === key ? (sort.desc ? " ↓" : " ↑") : ""}</span
                              >
                            </button>
                          </th>`,
                      )
                      .join("")}
                    <th aria-label="열기"></th>
                  </tr>
                </thead>
                <tbody>
                  ${projects
                    .map(
                      (p) =>
                        /* HTML */ `<tr
                          data-row-project="${App.esc(p.dataset_id)}"
                          class="${App.ui.selectedProjects.has(p.dataset_id) ? "selected" : ""}"
                        >
                          <td class="select-cell">
                            <input
                              type="checkbox"
                              data-select-project="${App.esc(p.dataset_id)}"
                              aria-label="${App.esc(p.client_name)} 선택"
                              ${App.ui.selectedProjects.has(p.dataset_id) ? "checked" : ""}
                            />
                          </td>
                          <td>
                            <strong title="${App.esc(p.client_name)}"
                              >${App.esc(p.client_name)}</strong
                            >
                          </td>
                          <td>${App.date(p.closing_date)}</td>
                          <td>${App.projectStatus(p)}</td>
                          <td>
                            ${App.projectReviewCount(p) === null
                              ? "—"
                              : `${App.projectReviewCount(p)}건`}
                          </td>
                          <td>${p.file_count}개</td>
                          <td>
                            ${p.updated_at
                              ? App.esc(App.runDateTime(p.updated_at, "").slice(0, 16))
                              : "—"}
                          </td>
                          <td>
                            <button class="link-button" data-project="${App.esc(p.dataset_id)}">
                              열기 →
                            </button>
                          </td>
                        </tr>`,
                    )
                    .join("") ||
                  /* HTML */ `<tr>
                    <td colspan="8" class="empty">
                      ${App.ui.projectTab === "archive"
                        ? "보관한 프로젝트가 없습니다."
                        : "업무함에 프로젝트가 없습니다. 보관함에서 꺼내거나 새 프로젝트를 만드세요."}
                    </td>
                  </tr>`}
                </tbody>
              </table>
            </div>
          </section>`
        : App.noResults(
            "아직 프로젝트가 없습니다",
            "새 프로젝트를 만들고 결산자료를 등록하세요.",
            '<a href="#new" class="original-link">새 프로젝트 →</a>',
          ))
    );
  };

  App.closingDateWarning = function closingDateWarning(value) {
    const expected = App.state.settings?.closing_date;
    return expected && value && value !== expected
      ? `현재 분석 설정은 ${App.date(expected)} 결산만 지원합니다.`
      : "";
  };

  App.newProjectPage = function newProjectPage() {
    const saved = App.ui.newProject,
      client = saved?.client_name ?? App.config.clientName,
      closing = saved?.closing_date || App.state.settings?.closing_date || App.config.closingDate;
    return (
      '<div class="new-project">' +
      App.heading(
        "새 프로젝트",
        "고객사와 결산일을 확인하고 결산자료를 등록하면 검토를 시작합니다.",
      ) +
      /* HTML */ `<section class="panel project-form">
        <div class="panel-heading"><h2>프로젝트 정보</h2></div>
        <div class="form-row">
          <div>
            <label for="project-client">고객사명</label
            ><input id="project-client" maxlength="60" value="${App.esc(client)}" />
          </div>
          <div>
            <label for="project-closing">결산일</label
            ><input id="project-closing" type="date" value="${App.esc(closing)}" />
          </div>
        </div>
        <div id="closing-warning" class="field-error" role="alert">
          ${App.esc(App.closingDateWarning(closing))}
        </div>
      </section>` +
      App.registrationPanel({ newProject: true }) +
      "</div>"
    );
  };
})();
