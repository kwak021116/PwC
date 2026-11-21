// Shared application module: core/ui.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.reviewText = function reviewText(v) {
    return v
      ? /* HTML */ `<span class="review-value ${App.esc(v.toLowerCase().replace(/\s/g, ""))}"
          >${App.esc(App.statusLabels[v] || v)}</span
        >`
      : "";
  };

  App.badge = function badge(v) {
    return v
      ? /* HTML */ `<span class="badge ${App.esc(v.toLowerCase().replace(/\s/g, ""))}"
          >${App.esc(App.statusLabels[v] || v)}</span
        >`
      : "";
  };

  App.toast = function toast(text) {
    App.query("#toast").textContent = text;
    App.query("#toast").classList.add("show");
    clearTimeout(App.ui.toastTimer);
    App.ui.toastTimer = setTimeout(() => App.query("#toast").classList.remove("show"), 3500);
  };

  App.heading = function heading(title, desc, actions = "") {
    return /* HTML */ `<div class="page-heading">
      <div>
        <h1>${App.esc(title)}</h1>
        <p>${App.esc(desc)}</p>
      </div>
      <div class="actions">${actions}</div>
    </div>`;
  };

  App.noResults = function noResults(title, message, link = "") {
    return /* HTML */ `<section class="panel empty">
      <span class="empty-icon">☷</span>
      <h3>${App.esc(title)}</h3>
      <p>${App.esc(message)}</p>
      ${link}
    </section>`;
  };

  App.errorBox = function errorBox(e) {
    return /* HTML */ `<div class="notice error" role="alert">
      <strong>${App.esc(e.message || "요청 실패")}</strong>${App.esc(e.code || "")}${e.traceId
        ? " · 문의 ID " + App.esc(e.traceId)
        : ""}
      <div><button data-action="reload" class="link-button">다시 조회</button></div>
    </div>`;
  };

  App.pager = function pager(page, total, size, kind) {
    const pages = Math.max(1, Math.ceil(total / size));
    return /* HTML */ `<div class="table-bottom">
      <span>전체 ${App.money(total)}건 · ${page} / ${pages} 페이지</span>
      <div class="actions">
        <button data-page="${kind}" data-value="${page - 1}" ${page <= 1 ? "disabled" : ""}>
          이전</button
        ><button data-page="${kind}" data-value="${page + 1}" ${page >= pages ? "disabled" : ""}>
          다음
        </button>
      </div>
    </div>`;
  };

  App.alignCaseColumns = function alignCaseColumns() {
    const table = App.query(".case-panel table");
    if (!table) return;
    table.querySelector("colgroup")?.remove();
    table.style.tableLayout = "auto";
    table.classList.remove("equal-case-columns");
    const cells = table.querySelectorAll("thead th");
    if (cells.length !== 7) return;
    const width = table.getBoundingClientRect().width,
      key = Math.round(width);
    const first = App.ui.caseColumnAnchors.get(key) || [
      cells[0].getBoundingClientRect().width,
      cells[1].getBoundingClientRect().width,
    ];
    App.ui.caseColumnAnchors.set(key, first);
    const equal = (width - first[0] - first[1]) / 5,
      group = document.createElement("colgroup");
    for (const size of [...first, ...Array(5).fill(equal)]) {
      const col = document.createElement("col");
      col.style.width = size + "px";
      group.append(col);
    }
    table.prepend(group);
    table.style.tableLayout = "fixed";
    table.classList.add("equal-case-columns");
  };

  App.fileUrl = function fileUrl(url) {
    if (!url) return "";
    return App.api.absoluteUrl(url) || "";
  };

  App.summaryCounts = function summaryCounts(run = App.state.run) {
    const c = run?.counts || {};
    return /* HTML */ `<div class="stats-strip">
      ${[
        ["선정 Case", "case_count"],
        ["검토 필요", "review"],
        ["판단 보류", "pending"],
        ["검토 완료", "closed"],
        ["미선정 거래", "not_selected_transactions"],
      ]
        .map(
          ([label, key]) =>
            /* HTML */ `<div>
              <span>${label}</span><strong>${c[key] ?? "—"} <span>건</span></strong>
            </div>`,
        )
        .join("")}
    </div>`;
  };

  App.runDateTime = function runDateTime(value, suffix = " 검토") {
    const timestamp = new Date(value);
    if (!value || Number.isNaN(timestamp.getTime())) return "실행 일시 미제공";
    const parts = new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    }).formatToParts(timestamp);
    const fields = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
    return `${fields.year}.${fields.month}.${fields.day} ${fields.hour}:${fields.minute}:${fields.second}${suffix}`;
  };

  // 회차 선택: 고르면 같은 탭의 그 회차 주소로 이동한다
  App.runPicker = function runPicker() {
    const runs = App.state.runs;
    return runs.length > 1
      ? /* HTML */ `<select id="run-picker" aria-label="검토 실행 선택">
          ${runs
            .map(
              (r) =>
                /* HTML */ `<option
                  value="${App.esc(r.run_id)}"
                  ${r.run_id === App.state.runId ? "selected" : ""}
                >
                  ${App.esc(App.runDateTime(r.started_at))}
                </option>`,
            )
            .join("")}
        </select>`
      : "";
  };

  App.ledgerTable = function ledgerTable(rows) {
    return /* HTML */ `<div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>전표번호</th>
            <th>거래처</th>
            <th>거래일</th>
            <th>계정 / 품목</th>
            <th>공급가액 (원)</th>
          </tr>
        </thead>
        <tbody>
          ${rows
            .map(
              (r) =>
                /* HTML */ `<tr>
                  <td>${App.esc(r.transaction_id)}</td>
                  <td>${App.esc(r.customer_name)}</td>
                  <td>${App.date(r.date)}</td>
                  <td>${App.esc(r.account || r.item || "—")}</td>
                  <td>${App.money(r.amount_krw)}</td>
                </tr>`,
            )
            .join("") || '<tr><td colspan="5">원장 데이터가 없습니다.</td></tr>'}
        </tbody>
      </table>
    </div>`;
  };

  App.modal = function modal(title, body, actions = "", context = {}) {
    App.ui.modalContext = {
      ...context,
      key: App.api.newKey(),
    };
    App.query("#modal").innerHTML = /* HTML */ `<button
        class="modal-close"
        data-action="close"
        aria-label="닫기"
      >
        ×
      </button>
      <h2 id="modal-title">${App.esc(title)}</h2>
      ${body}
      <div id="form-error" class="field-error" role="alert"></div>
      <div class="modal-actions"><button data-action="close">취소</button>${actions}</div>`;
    if (!App.query("#modal").open) App.query("#modal").showModal();
  };

  App.close = function close() {
    if (App.state.busy) return;
    App.query("#modal").close();
    App.ui.modalContext = null;
    App.state.files = [];
  };

  // 회차 결과가 아직 없을 때 Case·원장·요청 탭에 보이는 안내
  App.notReady = function notReady() {
    const run = App.state.run,
      overview = `<a href="${App.link("overview")}" class="original-link">진행 · 요약 보기 →</a>`;
    if (!run)
      return App.noResults(
        "아직 실행한 검토가 없습니다",
        "진행 · 요약에서 자료를 확인하고 검토를 시작하세요.",
        overview,
      );
    const done = App.state.runs.find((r) => r.status === "Completed");
    return App.noResults(
      run.status === "Failed" ? "검토가 실패했습니다" : "검토가 진행 중입니다",
      "검토가 끝나면 결과를 확인할 수 있습니다.",
      overview +
        (done && done.run_id !== run.run_id
          ? ` <a href="${App.link(App.route().name, null, done.run_id === App.latestRunId() ? null : done.run_id)}" class="original-link">이전 실행 결과 보기 →</a>`
          : ""),
    );
  };
})();
