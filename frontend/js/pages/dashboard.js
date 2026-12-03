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

  // 요약: 실행 전이면 자료 등록, 끝나면 검토 결과 요약 (진행 중·실패는 탭 밖 진행 화면)
  App.overview = function overview() {
    const run = App.state.run;
    if (!run)
      return (
        App.heading("요약", "등록 자료를 확인하고 검토를 시작합니다.") +
        App.registrationPanel() +
        (App.pendingUploadFiles().length ? App.registeredFiles() : "")
      );
    if (run.status !== "Completed") return App.heading("요약", "") + App.notReady();
    return (
      /* HTML */ `<div class="review-dashboard has-review-results">` +
      App.heading(
        "요약",
        `${App.projectStage(run).label} · ${App.runDateTime(run.started_at, "")} 시작`,
        App.runPicker(),
      ) +
      App.reviewSummary() +
      "</div>"
    );
  };

  // 검토 숫자: 요약 "검토 진행" 칸, 검토 마감 버튼과 확인 창이 같이 쓴다
  App.reviewTotals = function reviewTotals() {
    const cs = App.state.summaryCases,
      needs = cs.filter((x) => x.human_decision !== "NotRequired"),
      requests = App.state.summaryRequests;
    return {
      needs: needs.length,
      decided: needs.filter((x) => x.stage === "Done").length,
      waiting: needs.filter((x) => x.stage === "Waiting").length,
      left: cs.filter((x) => x.stage !== "Done").length,
      proposed: cs.reduce((sum, x) => sum + (x.adjustment_amount_krw || 0), 0),
      confirmed: needs
        .filter((x) => x.human_decision === "Approved")
        .reduce((sum, x) => sum + ((x.reviewer_adjustment_krw ?? x.adjustment_amount_krw) || 0), 0),
      sent: requests.filter((r) => r.status === "Sent").length, // 자료를 아직 못 받은 요청
    };
  };
  App.eok = (v) => (v / 1e8).toLocaleString("ko-KR", { maximumFractionDigits: 1 });

  // 검토 마감: 본문 오른쪽 위, 모든 탭 공통. 늘 보이고, 남은 검토가 있으면 잠김 (docs/회계사-검토-흐름.md 4)
  App.closeButton = function closeButton() {
    if (App.state.run.graph_state !== "WaitingHuman" || App.viewingOldRun()) return "";
    const { left } = App.reviewTotals();
    return /* HTML */ `<button
      class="primary"
      data-action="close-review"
      ${left || App.state.busy ? "disabled" : ""}
    >
      검토 마감
    </button>`;
  };

  // 나눠 그린 막대 하나 + 범례. 색은 월별 매출 그래프와 같은 말: 주황 = 강조, 회색 = 나머지
  // parts: [이름, 비율(0~1), 범례 글자, 색 이름(진행: current·mid·rest, 분류: adjust·judge·data·link·clear)]
  App.splitBar = (parts) =>
    /* HTML */ `<div class="progress-track split-bar">
        ${parts
          .map(
            ([, ratio, , tone]) =>
              /* HTML */ `<div class="split-${tone}" style="width:${ratio * 100}%"></div>`,
          )
          .join("")}
      </div>
      <div class="chart-legend">
        ${parts
          .map(
            ([name, , text, tone]) =>
              /* HTML */ `<span
                ><i class="split-${tone}"></i>${App.esc(name)} ${App.esc(text)}</span
              >`,
          )
          .join("")}
      </div>`;

  // 요약은 두 축을 섞지 않는다. 위 = AI 검토 결과 (회계사가 무엇을 하든 그대로),
  // 아래 = 검토 진행 (일할수록 바뀜). 각 칸은 왼쪽 큰 숫자 하나, 오른쪽 막대와 필요한 줄만
  App.reviewSummary = function reviewSummary() {
    const cs = App.state.summaryCases,
      c = App.state.run.counts || {},
      eok = App.eok,
      pct = (part, whole) =>
        whole ? ((part / whole) * 100).toLocaleString("ko-KR", { maximumFractionDigits: 1 }) : "0",
      candidates = cs.filter((x) => x.adjustment_amount_krw),
      t = App.reviewTotals(),
      { proposed, confirmed, decided, waiting } = t,
      todo = t.needs - decided - waiting;
    // AI 선별 거래(Case에 담긴 원장 거래)만 검토 사유로 나눈다 (이상 없음은 그리지 않음). 한 거래가 여러 Case에 들면 앞선 사유로 한 번만 센다
    const reasons = Object.keys(App.reasonLabels),
      sorted = new Map();
    for (const r of reasons)
      for (const x of cs.filter((x) => x.reason === r))
        for (const t of x.transactions || [])
          if (!sorted.has(t.transaction_id)) sorted.set(t.transaction_id, r);
    const total = Math.max(c.total_transactions || 0, sorted.size),
      flagged = sorted.size,
      count = (r) => [...sorted.values()].filter((v) => v === r).length,
      parts = reasons
        .map((r) => [App.reasonLabels[r], count(r), r.toLowerCase()])
        .filter(([, n]) => n > 0)
        .map(([name, n, tone]) => [name, n / flagged, `${App.money(n)}건`, tone]);
    return /* HTML */ `<div class="summary-stack">
      <section class="panel">
        <div class="panel-heading">
          <div>
            <h2>AI 검토 결과</h2>
            <p>
              AI가 전체 거래 ${App.money(total)}건 중 ${App.money(flagged)}건(전체의
              ${pct(flagged, total)}%)을 선별해 Case ${cs.length}건으로 올렸습니다.
            </p>
            ${c.normal_contracts
              ? /* HTML */ `<p>
                  계약서·증빙과 대조해 이상 없음으로 본
                  <strong class="normal-text">정상 종결 계약 ${App.money(c.normal_contracts)}건</strong>
                  (거래 ${App.money(c.normal_transactions)}건 · ${eok(c.normal_amount_krw)}억 원).
                  <a class="original-link" href="${App.link("cases")}" data-filter-go="Normal"
                    >정상 계약 보기 →</a
                  >
                </p>`
              : ""}
          </div>
        </div>
        <div class="summary-body">
          <div>
            <div class="kpi-label">조정 후보</div>
            <div class="kpi-value">${eok(proposed)}<small>억 원</small></div>
            <div class="kpi-sub">
              ${candidates.length}건${c.sales_amount_krw
                ? ` · 매출의 ${pct(proposed, c.sales_amount_krw)}%`
                : ""}
            </div>
          </div>
          <div>
            ${parts.length
              ? /* HTML */ `<h3 class="summary-bar-title">
                    AI 선별 거래 <small>${App.money(flagged)}건 · 검토 사유별</small>
                  </h3>
                  ${App.splitBar(parts)}`
              : ""}
          </div>
        </div>
      </section>
      <section class="panel">
        <div class="panel-heading">
          <div>
            <h2>검토 진행</h2>
            <p>완료까지 남은 검토입니다. 결정하고 자료를 받을수록 바뀝니다.</p>
          </div>
          <a class="original-link" href="${App.link("cases")}">결산검토 목록 →</a>
        </div>
        <div class="summary-body">
          <div>
            <div class="kpi-label">남은 검토</div>
            <div class="kpi-value">${todo + waiting}<small>건</small></div>
            <div class="kpi-sub">검토할 ${t.needs}건 중</div>
          </div>
          <div>
            <h3 class="summary-bar-title">진행</h3>
            ${App.splitBar([
              ["완료", t.needs ? decided / t.needs : 0, `${decided}건`, "current"],
              ["자료 대기", t.needs ? waiting / t.needs : 0, `${waiting}건`, "mid"],
              ["미결", t.needs ? todo / t.needs : 0, `${todo}건`, "rest"],
            ])}
            <dl class="summary-rows">
              <div>
                <dt>확정 조정</dt>
                <dd>${eok(confirmed)}억 원 <small>AI 조정 후보 ${eok(proposed)}억 원 중</small></dd>
              </div>
            </dl>
          </div>
        </div>
      </section>
      ${App.monthlyFlow()} ${App.customerConcentration()}
    </div>`;
  };

  // 월별 거래: 원장 달별 매출·비용 막대 (억 원 눈금 하나), 결산월은 축 글자만 굵게,
  // 축 아래 "AI 선별" 줄에 그 달 AI 선별 거래 수. 달에 올리면 금액·건수 (docs/회계사-검토-흐름.md)
  App.monthlyFlow = function monthlyFlow() {
    const months = App.state.summaryMonthly || [];
    if (!months.length) return "";
    const flagged = new Map();
    for (const c of App.state.summaryCases)
      for (const t of c.transactions || [])
        if (t.date) flagged.set(t.transaction_id, String(t.date).slice(0, 7));
    const caseCount = (m) => [...flagged.values()].filter((v) => v === m).length,
      closing = String(App.state.dataset?.closing_date || "").slice(0, 7),
      year = closing.slice(0, 4),
      label = (m) =>
        (m.slice(0, 4) === year ? "" : m.slice(2, 4) + ".") + Number(m.slice(5)) + "월";
    // 눈금: 1·2·2.5·5 × 10^k 중 4칸 안팎이 되는 간격
    const peak = Math.max(1, ...months.flatMap((m) => [m.sales_krw, m.expenses_krw])),
      raw = peak / 4,
      unit = 10 ** Math.floor(Math.log10(raw)),
      step = [1, 2, 2.5, 5, 10].map((x) => x * unit).find((x) => x >= raw),
      top = Math.ceil(peak / step) * step,
      ticks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step),
      h = (v) => `${(v / top) * 100}%`;
    return /* HTML */ `<section class="panel">
      <div class="panel-heading">
        <div>
          <h2>월별 거래</h2>
          <p>원장 기준 달별 매출·비용과, 그 달 AI 선별 거래 수입니다.</p>
        </div>
        <div class="chart-legend">
          <span><i class="flow-sales"></i>매출</span><span><i class="flow-expenses"></i>비용</span>
        </div>
      </div>
      <div class="flow" style="--months:${months.length}">
        <div class="flow-plot" role="group" aria-label="원장 월별 매출·비용 (억 원)">
          ${ticks
            .map(
              (v) =>
                /* HTML */ `<div class="flow-grid" style="bottom:${h(v)}">
                  <span>${App.eok(v)}${v ? "" : " 억 원"}</span>
                </div>`,
            )
            .join("")}
          <div class="flow-cols">
            ${months
              .map((m) => {
                const n = caseCount(m.month),
                  close = m.month === closing;
                return /* HTML */ `<div
                  class="flow-col"
                  tabindex="0"
                  aria-label="${label(m.month)} 매출 ${App.money(
                    m.sales_krw,
                  )}원 ${m.sales_count}건, 비용 ${App.money(
                    m.expenses_krw,
                  )}원 ${m.expenses_count}건, AI 선별 ${n}건"
                >
                  <div class="flow-bar flow-sales" style="height:${h(m.sales_krw)}"></div>
                  <div class="flow-bar flow-expenses" style="height:${h(m.expenses_krw)}"></div>
                  <div class="flow-tip" aria-hidden="true">
                    <strong>${label(m.month)}${close ? " · 결산월" : ""}</strong>
                    <span><i class="flow-sales"></i>매출</span
                    ><em>${App.eok(m.sales_krw)}억 원 · ${m.sales_count}건</em>
                    <span><i class="flow-expenses"></i>비용</span
                    ><em>${App.eok(m.expenses_krw)}억 원 · ${m.expenses_count}건</em>
                    <span>AI 선별</span><em>${n}건</em>
                  </div>
                </div>`;
              })
              .join("")}
          </div>
        </div>
        <div class="flow-axis" aria-hidden="true">
          <span></span>${months
            .map(
              (m) =>
                `<span class="${m.month === closing ? "closing" : ""}">${label(m.month)}</span>`,
            )
            .join("")}
        </div>
        <div class="flow-cases">
          <span>AI 선별</span>${months
            .map((m) => {
              const n = caseCount(m.month);
              return `<span class="${n ? "has" : ""}">${n || "–"}</span>`;
            })
            .join("")}
        </div>
      </div>
    </section>`;
  };

  // 거래처 집중도: 매출·비용 각각 상위 5곳의 금액·비중·거래 수, 그 거래처의 AI 선별 거래 수.
  // 막대 길이는 1위 대비, 비중 %는 전체 대비 (docs/회계사-검토-흐름.md)
  App.customerConcentration = function customerConcentration() {
    const all = App.state.summaryCustomers || [];
    if (!all.length) return "";
    const flagged = new Map();
    for (const c of App.state.summaryCases)
      for (const t of c.transactions || [])
        flagged.set(t.transaction_id, `${t.ledger_type}:${t.customer_code || t.customer_name}`);
    const caseCount = (key) => [...flagged.values()].filter((v) => v === key).length,
      pct = (part, whole) =>
        whole ? ((part / whole) * 100).toLocaleString("ko-KR", { maximumFractionDigits: 1 }) : "0";
    const side = (type, name) => {
      const rows = all.filter((g) => g.ledger_type === type);
      if (!rows.length) return "";
      const total = rows.reduce((sum, g) => sum + g.amount_krw, 0),
        top = rows.slice(0, 5),
        topSum = top.reduce((sum, g) => sum + g.amount_krw, 0),
        rest = rows.length - top.length;
      return /* HTML */ `<div class="conc">
        <h3 class="summary-bar-title">${name} <small>거래처 ${rows.length}곳</small></h3>
        <p class="conc-head">
          상위 ${top.length}곳이 ${name}의 <strong>${pct(topSum, total)}%</strong>
        </p>
        <ol class="conc-list">
          ${top
            .map((g) => {
              const n = caseCount(`${type}:${g.customer_code || g.customer_name}`);
              return /* HTML */ `<li>
                <span class="conc-name">${App.esc(g.customer_name || g.customer_code || "-")}</span>
                <span class="conc-bar"
                  ><i
                    class="flow-${type}"
                    style="width:${(g.amount_krw / top[0].amount_krw) * 100}%"
                  ></i
                ></span>
                <em
                  >${(g.amount_krw / 1e8).toLocaleString("ko-KR", {
                    minimumFractionDigits: 1,
                    maximumFractionDigits: 1,
                  })}억</em
                >
                <em>${pct(g.amount_krw, total)}%</em>
                <small>${g.count}건${n ? ` · <b>선별 ${n}</b>` : ""}</small>
              </li>`;
            })
            .join("")}
        </ol>
        ${rest > 0
          ? /* HTML */ `<p class="conc-rest">그 외 ${rest}곳 · ${pct(total - topSum, total)}%</p>`
          : ""}
      </div>`;
    };
    return /* HTML */ `<section class="panel">
      <div class="panel-heading">
        <div>
          <h2>거래처 집중도</h2>
          <p>원장 금액 기준 상위 거래처입니다. 선별은 그 거래처의 AI 선별 거래 수입니다.</p>
        </div>
      </div>
      <div class="conc-grid">${side("sales", "매출")}${side("expenses", "비용")}</div>
    </section>`;
  };

  // 진행 화면: 어느 탭에도 속하지 않는다. 실행 중·실패일 때만 열리고, 끝나면 요약으로 넘어간다
  App.runView = function runView() {
    const run = App.state.run;
    return (
      App.heading(
        "검토 실행",
        run.status === "Failed"
          ? "검토가 끝나지 않았습니다. 오류를 확인하고 다시 시작하세요."
          : "결산자료를 검토하고 있습니다. 끝나면 요약으로 이동합니다.",
      ) + App.progress()
    );
  };
})();
