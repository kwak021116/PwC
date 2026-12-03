// Shared application module: pages/cases.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  // 회계사가 행에 다는 색 플래그. 뜻은 정하지 않고 각자 쓰기 나름.
  // 빈 깃발과 색 깃발은 같은 선 모양 (색 깃발은 같은 색으로 안을 채움)
  App.flagColors = [
    ["red", "빨강"],
    ["yellow", "노랑"],
    ["green", "초록"],
    ["gray", "회색"],
  ];
  App.flagIcon = (flag) =>
    `<svg class="flag-icon${flag ? " flag-" + flag : ""}" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5a5 5 0 0 1 7 0a5 5 0 0 0 7 0v9a5 5 0 0 1 -7 0a5 5 0 0 0 -7 0v-9z"/><path d="M5 21v-7"/></svg>`;
  App.flagCell = function flagCell(c) {
    const label = App.flagColors.find(([value]) => value === c.flag)?.[1];
    return /* HTML */ `<td class="flag-cell${c.flag ? " flagged" : ""}">
      <button
        class="flag-button"
        data-flag-open="${App.esc(c.case_id)}"
        aria-label="${label ? `${label} 플래그 · 바꾸기` : "플래그 달기"}"
        aria-expanded="${App.ui.flagMenu === c.case_id}"
      >
        ${App.flagIcon(c.flag)}
      </button>
      ${App.ui.flagMenu === c.case_id
        ? /* HTML */ `<div class="flag-menu" role="menu">
            ${App.flagColors
              .map(
                ([value, name]) =>
                  /* HTML */ `<button
                    role="menuitem"
                    class="${c.flag === value ? "active" : ""}"
                    data-set-flag="${value}"
                    data-flag-case="${App.esc(c.case_id)}"
                    aria-label="${name} 플래그"
                  >
                    ${App.flagIcon(value)}
                  </button>`,
              )
              .join("")}${c.flag
              ? /* HTML */ `<button
                  role="menuitem"
                  class="flag-clear"
                  data-set-flag=""
                  data-flag-case="${App.esc(c.case_id)}"
                >
                  해제
                </button>`
              : ""}
          </div>`
        : ""}
    </td>`;
  };
  // 정렬할 수 있는 열: [서버 정렬 키, 머리글]. 금액·검토 사유는 처음 누르면 큰 것(조정 후보)부터
  App.caseColumns = [
    ["customer", "CASE / 거래처"],
    ["amount", "유형 · 금액 (원)"],
    ["reason", "검토 사유"],
    ["evidence", "자료"],
    ["progress", "진행"],
  ];
  App.reasonText = (r) =>
    /* HTML */ `<span class="review-value reason-${App.esc((r || "").toLowerCase())}"
      >${App.esc(App.reasonLabels[r] || "-")}</span
    >`;
  // 진행: 미결 · 자료 대기, 완료면 결정 (검토 완료 · 다르게 판단 · 불필요)
  App.progressText = (c) =>
    c.stage === "Done"
      ? App.reviewText(c.human_decision)
      : /* HTML */ `<span class="review-value ${c.stage === "Waiting" ? "pending" : ""}"
          >${App.esc(App.stageLabels[c.stage] || "-")}</span
        >`;
  // 기본은 검토 사유순 (조정 후보부터), 프로젝트 목록처럼 머리글에 화살표로 보인다
  App.ui.caseSort = { key: "reason", desc: true };

  App.caseTable = function caseTable() {
    const sort = App.ui.caseSort;
    return /* HTML */ `<section class="panel case-panel">
      <div class="panel-heading">
        <div>
          <h2>
            결산검토 목록 <span class="muted" style="font-size:13px">${App.state.caseTotal}건</span>
          </h2>
          <p>선택 실행의 검증된 결과와 자료 부족 사례입니다.</p>
        </div>
      </div>
      <div class="toolbar">
        <div class="filters">
          ${[
            ["", "전체"],
            ["Todo", "미결"],
            ["Normal", "정상"],
            ["Waiting", "자료 대기"],
            ["Done", "완료"],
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
        <table class="case-table">
          <colgroup>
            <col class="col-flag" />
            <col class="col-case" />
            <col class="col-issue" />
            <col class="col-reason" />
            <col class="col-evidence" />
            <col class="col-progress" />
            <col class="col-open" />
          </colgroup>
          <thead>
            <tr>
              <th class="flag-cell" aria-label="플래그"></th>
              ${App.caseColumns
                .map(
                  ([key, label]) =>
                    /* HTML */ `<th
                      aria-sort="${sort.key === key
                        ? sort.desc
                          ? "descending"
                          : "ascending"
                        : "none"}"
                    >
                      <button class="sort-button" data-case-sort="${key}">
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
            ${App.state.cases
              .map(
                (c) =>
                  /* HTML */ `<tr data-case="${App.esc(c.case_id)}">
                    ${App.flagCell(c)}
                    <td>
                      <strong>${App.esc(c.customer_name)}</strong
                      ><small>${App.esc(c.case_id)}</small>
                    </td>
                    <td>
                      ${c.reason === "Normal"
                        ? '<span class="row-spacer" aria-hidden="true"></span>' /* 유형 한 줄 높이를 위아래로 나눠 가운데 정렬 */
                        : App.esc(c.issue)}
                      <div class="amount">거래 합계 ${App.money(c.transaction_amount_krw)}</div>
                      <small
                        >조정 후보
                        ${App.adjustmentText(c)}${c.adjustment_amount_krw !== null
                          ? "원"
                          : ""}</small
                      >${c.reason === "Normal" ? '<span class="row-spacer" aria-hidden="true"></span>' : ""}
                    </td>
                    <td>${App.reasonText(c.reason)}</td>
                    <td>
                      <span
                        class="review-value ${App.esc(
                          (c.evidence || "Insufficient").toLowerCase().replace(/\s/g, ""),
                        )}"
                        >${App.esc(App.statusLabels[c.evidence] || c.evidence)}</span
                      >
                    </td>
                    <td>${App.progressText(c)}</td>
                    <td>
                      <button class="link-button" data-case="${App.esc(c.case_id)}">
                        ${c.stage === "Done" ? "리포트" : "검토"} →
                      </button>
                    </td>
                  </tr>`,
              )
              .join("") ||
            /* HTML */ `<tr>
              <td colspan="7" class="empty">조건에 맞는 검토 목록이 없습니다.</td>
            </tr>`}
          </tbody>
        </table>
      </div>
      ${App.pager(App.state.casePage, App.state.caseTotal, 20, "cases")}
    </section>`;
  };
})();
