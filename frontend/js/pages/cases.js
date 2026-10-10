// Shared application module: pages/cases.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.caseTable = function caseTable(compact = false) {
    return /* HTML */ `<section class="panel case-panel">
      <div class="panel-heading">
        <div>
          <h2>
            결산검토 목록 <span class="muted" style="font-size:12px">${App.state.caseTotal}건</span>
          </h2>
          <p>선택 실행의 검증된 결과와 자료 부족 사례입니다.</p>
        </div>
        ${compact ? '<a class="original-link" href="#cases">전체 목록 →</a>' : ""}
      </div>
      ${compact ? App.summaryCounts(App.ui.dashboardRun) : ""}
      <div class="toolbar">
        <div class="filters">
          ${[
            ["", "전체"],
            ["Review", "검토 필요"],
            ["Pending", "판단 보류"],
            ["Closed", "검토 완료"],
          ]
            .map(
              ([value, label]) =>
                /* HTML */ `<button
                  class="filter ${App.state.filter === value ? "active" : ""}"
                  data-filter="${value}"
                >
                  ${label}
                </button>`,
            )
            .join("")}
        </div>
        <input
          type="search"
          id="case-search"
          aria-label="Case 검색"
          placeholder="거래처 또는 Case 검색"
          value="${App.esc(App.state.search)}"
        />
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>CASE / 거래처</th>
              <th>유형 · 금액 (원)</th>
              <th>위험도</th>
              <th>자료</th>
              <th>검토 상태</th>
              <th>검토 결정</th>
              <th>상세</th>
            </tr>
          </thead>
          <tbody>
            ${App.state.cases
              .map(
                (c) =>
                  /* HTML */ `<tr>
                    <td>
                      <strong>${App.esc(c.customer_name)}</strong
                      ><small>${App.esc(c.case_id)}</small>
                    </td>
                    <td>
                      ${App.esc(c.issue)}
                      <div class="amount">거래 합계 ${App.money(c.transaction_amount_krw)}</div>
                      <small
                        >조정 후보
                        ${App.money(c.adjustment_amount_krw)}${c.adjustment_amount_krw !== null
                          ? "원"
                          : ""}</small
                      >
                    </td>
                    <td>
                      <span class="review-value ${App.esc(c.risk.toLowerCase().replace(/\s/g, ""))}"
                        >${App.esc(App.statusLabels[c.risk] || c.risk)}</span
                      >
                    </td>
                    <td>
                      <span
                        class="review-value ${App.esc(c.evidence.toLowerCase().replace(/\s/g, ""))}"
                        >${App.esc(App.statusLabels[c.evidence] || c.evidence)}</span
                      >
                    </td>
                    <td>
                      ${App.reviewText(c.status)}${c.processing_state === "Reprocessing"
                        ? " · " + App.reviewText("Reprocessing")
                        : ""}
                    </td>
                    <td>${App.reviewText(c.human_decision)}</td>
                    <td>
                      <button
                        class="link-button ${c.status === "Pending"
                          ? "case-pending-button"
                          : c.status === "Closed"
                            ? "case-report-button"
                            : ""}"
                        data-case="${App.esc(c.case_id)}"
                      >
                        ${c.status === "Pending"
                          ? "보류 확인"
                          : c.status === "Closed"
                            ? "리포트"
                            : "검토"}
                        →
                      </button>
                    </td>
                  </tr>`,
              )
              .join("") ||
            /* HTML */ `<tr>
              <td colspan="7" class="empty">
                ${App.config.mode === "mock" && !App.state.filter && !App.state.search
                  ? "목업은 업로드 파일을 분석하지 않습니다. A테크 예시자료로 검토 결과를 체험할 수 있습니다."
                  : "조건에 맞는 검토 목록이 없습니다."}
              </td>
            </tr>`}
          </tbody>
        </table>
      </div>
      ${App.pager(App.state.casePage, App.state.caseTotal, 20, "cases")}
    </section>`;
  };
})();
