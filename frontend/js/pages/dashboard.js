// Shared application module: pages/dashboard.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.financialOverview = function financialOverview() {
    const rows = App.state.dataset?.financial_summary || [],
      monthly = App.state.dataset?.monthly_sales || [];
    if (!rows.length && !monthly.length) return "";
    const max = Math.max(
      1,
      ...monthly.flatMap((m) => [m.prior_amount_krw || 0, m.current_amount_krw || 0]),
    );
    return /* HTML */ `<div class="kpi-grid">
        ${rows
          .map(
            (r) =>
              /* HTML */ `<div class="kpi">
                <div class="kpi-label">${App.esc(r.metric)}</div>
                <div class="kpi-value">
                  ${r.unit === "KRW"
                    ? App.money(r.current_value / 1e8)
                    : (r.current_value * 100).toFixed(1)}<small
                    >${r.unit === "KRW" ? "억 원" : "%"}</small
                  >
                </div>
              </div>`,
          )
          .join("")}
      </div>
      ${monthly.length
        ? /* HTML */ `<section class="panel">
            <div class="panel-heading">
              <h2>재무요약 기준 월별 매출</h2>
              <div class="chart-legend">
                <span><i></i>${monthly[0].prior_year}</span
                ><span><i class="current"></i>${monthly[0].current_year}</span>
              </div>
            </div>
            <div class="chart" role="group" aria-label="재무요약의 전년·당년 월별 매출 비교">
              ${monthly
                .map(
                  (m) =>
                    /* HTML */ `<div class="chart-col">
                      <div class="bars">
                        ${[
                          [m.prior_amount_krw, m.prior_year, ""],
                          [m.current_amount_krw, m.current_year, " current"],
                        ]
                          .map(
                            ([amount, year, className]) =>
                              /* HTML */ `<div
                                class="bar${className}"
                                tabindex="0"
                                aria-label="${year}년 ${m.month}월 매출 ${App.money(amount)}원"
                                style="height:${(amount / max) * 140}px"
                              >
                                <span class="sales-tooltip" aria-hidden="true"
                                  >${App.money(amount)}원</span
                                >
                              </div>`,
                          )
                          .join("")}
                      </div>
                      <span>${m.month}월</span>
                    </div>`,
                )
                .join("")}
            </div>
            <p class="source">
              출처: 등록 재무요약 · ${App.esc(monthly[0].source?.sheet || "월별매출")}
            </p>
          </section>`
        : ""}`;
  };

  // 진행·요약: 실행 전이면 자료 등록, 진행 중·실패면 단계 진행, 완료면 요약
  App.overview = function overview() {
    const run = App.state.run;
    if (!run)
      return (
        App.heading(
          "진행 · 요약",
          "등록 자료를 확인하고 검토를 시작합니다.",
          App.archiveButton(App.state.datasetId, App.state.dataset?.archived),
        ) +
        App.registrationPanel() +
        (App.pendingUploadFiles().length ? App.registeredFiles() : "")
      );
    if (run.status !== "Completed")
      return (
        App.heading(
          "진행 · 요약",
          `${run.status === "Failed" ? "다시 시작 필요" : App.projectStage(run).label} · ${App.runDateTime(run.started_at, "")} 시작`,
          App.runPicker() + App.archiveButton(App.state.datasetId, App.state.dataset?.archived),
        ) + App.progress()
      );
    return (
      /* HTML */ `<div class="review-dashboard has-review-results">` +
      App.heading(
        "진행 · 요약",
        `${App.projectStage(run).label} · ${App.runDateTime(run.started_at, "")} 시작`,
        App.runPicker() + App.archiveButton(App.state.datasetId, App.state.dataset?.archived),
      ) +
      App.financialOverview() +
      App.caseTable(true) +
      "</div>"
    );
  };
})();
