// Shared application module: pages/case-detail.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.controlSummary = function controlSummary(checks = []) {
    const groups = [
      {
        label: "자료·계약 조건",
        codes: /^(EVIDENCE_|BASIS_|REQUIRED_BASIS_|STAGE3_|MAINTENANCE_SCOPE)/,
      },
      { label: "계산 결과", codes: /^(CALC_|MAINTENANCE_LIMIT)/ },
      {
        label: "검토 상태·후속조치",
        codes: /^(CASE_ID_|STAGE2_|CLOSED_|REVIEW_QUESTION_|STATUS_|HUMAN_|ACTION_|VERIFIED_)/,
      },
      {
        label: "검토의견·판단 근거",
        codes: /^AI_/,
      },
    ];
    const checkLabels = {
      EVIDENCE_SOURCE: "원문 인용",
      EVIDENCE_CONDITION_LINKS: "계약 조건의 근거",
      EVIDENCE_RATE_VALUE: "계약 비율",
      EVIDENCE_GATE: "필수 자료 확보",
      BASIS_REFERENCES_EXIST: "검토의견의 근거자료",
      REQUIRED_BASIS_TYPES_CITED: "필수 증빙·계산 인용",
      STAGE3_REQUIRED_EVIDENCE_POLICY: "필수 증빙 충족 여부",
      MAINTENANCE_SCOPE_MATCH: "계약 작업범위·완료보고서",
      CALC_BUNDLE: "계산 실행 상태",
      CALC_EVIDENCE_LINKS: "계산에 사용한 근거",
      CALC_RESULT: "계산값 재검산",
      CALC_BASE_SCOPE: "계약상 계산 기준",
      MAINTENANCE_LIMIT_CONDITION: "유지보수 합계·계약 한도",
      CASE_ID_MATCH: "검토 대상 일치",
      STAGE2_FINDING_ASSESSMENTS: "경고별 검토 근거",
      CLOSED_FINDINGS_RESOLVED: "종결 전 경고 해소",
      REVIEW_QUESTION_DOCUMENTED: "회계사 검토 쟁점",
      STATUS_EVIDENCE_RISK_CONSISTENCY: "위험도·자료·검토 상태",
      HUMAN_DECISION_GATE: "회계사 판단 절차",
      ACTION_STATUS_CONSISTENCY: "검토 상태·후속조치 일치",
      VERIFIED_EXPOSURE_RISK: "조정 대상 금액·위험도",
      AI_ACCOUNTING_REASONING: "회계 논리",
      AI_DISPOSITION_SUPPORTED: "위험도·검토 상태",
      AI_FINDING_RESOLUTION_SUPPORTED: "경고 해소 근거",
      AI_NORMAL_TRANSACTION: "정상거래 판단 근거",
      AI_OPINION_GROUNDED: "검토의견의 근거",
      AI_REVIEWED_REFERENCES_VALID: "검토한 자료의 유효성",
    };
    for (const check of checks) {
      let group = groups.find((item) => item.codes?.test(check.code || ""));
      if (!group) {
        const label = check.label || "검증 항목";
        group = groups.find((item) => !item.codes && item.label === label);
        if (!group) {
          group = { label };
          groups.push(group);
        }
      }
      (group.checks ||= []).push(check);
    }
    return groups
      .filter((group) => group.checks?.length)
      .map((group) => {
        const failed = group.checks.filter((check) => check.passed === false);
        const unconfirmed = group.checks.filter(
          (check) => check.passed !== true && check.passed !== false,
        );
        const attention = [...failed, ...unconfirmed];
        return {
          label: group.label,
          passed: failed.length ? false : unconfirmed.length ? null : true,
          message: attention.length
            ? [...new Set(attention.map((check) => check.message || check.label))].join(" · ")
            : [
                ...new Set(
                  group.checks.map(
                    (check) => checkLabels[(check.code || "").split(":")[0]] || check.label,
                  ),
                ),
              ].join(" · ") + " 확인 완료",
        };
      });
  };
  App.calculationResult = function calculationResult(x) {
    if (!x || x.status === "Skipped" || x.result === null) return "미산정";
    return x.result_unit === "KRW"
      ? App.money(x.result) + "원"
      : typeof x.result === "boolean"
        ? x.result
          ? "조건 충족"
          : "조건 미충족"
        : App.esc(x.result);
  };

  App.detailCalculation = function detailCalculation(c) {
    const x = c.calculation;
    if (!x) return "";
    const labels = {
      base_amount: "계산 대상 합계",
      threshold_amount: "적용 기준 금액",
      threshold_inclusive: "기준 금액 포함 여부",
      condition_met: "조건 충족 여부",
      annual_sales_krw: "연간 거래 합계",
      threshold_krw: "적용 기준 금액",
      rate: "적용률",
      closing_date: "결산일",
      inspection_date: "검수일",
      acceptance_date: "최종 검수일",
      maintenance_total_krw: "유지보수 비용 합계",
      limit_krw: "계약 한도",
      recognition_date: "인식 기준일",
      transaction_date: "원장 기록일",
      total_expense_krw: "비용 합계",
      contract_limit_krw: "계약 한도",
    };
    return /* HTML */ `<section class="detail-section">
      <div class="detail-section-title">
        <h2>계산 근거</h2>
        <span class="detail-muted"
          >${x.status === "Skipped"
            ? "자료 부족으로 계산 보류"
            : x.status === "Completed"
              ? "계산 완료"
              : App.esc(x.status)}</span
        >
      </div>
      ${x.status === "Skipped"
        ? '<p class="detail-muted">핵심 근거자료가 확보되면 계산과 판단을 진행합니다.</p>'
        : /* HTML */ `<dl class="detail-facts">
            ${Object.entries(x.inputs || {})
              .map(
                ([k, v]) =>
                  /* HTML */ `<div>
                    <dt>${App.esc(labels[k] || k)}</dt>
                    <dd>
                      ${k === "rate"
                        ? Number(v) * 100 + "%"
                        : typeof v === "number"
                          ? App.money(v)
                          : typeof v === "boolean"
                            ? v
                              ? "예"
                              : "아니요"
                            : App.esc(v)}
                    </dd>
                  </div>`,
              )
              .join("")}
            <div class="detail-result">
              <dt>계산 결과</dt>
              <dd>${App.calculationResult(x)}</dd>
            </div>
          </dl> `}
    </section>`;
  };

  App.detailOverview = function detailOverview(c) {
    return /* HTML */ `<div class="case-summary-grid">
      <div>
        <section class="detail-section">
          <div class="detail-section-title"><h2>검토의견</h2></div>
          <p class="detail-opinion">${App.esc(c.review_opinion)}</p>
          <div class="detail-followup">
            <span>후속조치</span><strong>${App.esc(c.action)}</strong>
          </div>
          ${c.timeline?.length
            ? /* HTML */ `<div class="detail-timeline">
                ${c.timeline
                  .map(
                    (t) =>
                      /* HTML */ `<div>
                        <span>${App.esc(t.label)}</span><strong>${App.date(t.date)}</strong>
                      </div>`,
                  )
                  .join("")}
              </div>`
            : ""}
        </section>
        ${App.detailCalculation(c)}
      </div>
      <aside>
        <section class="detail-section">
          <div class="detail-section-title"><h2>현재 판단</h2></div>
          <dl class="detail-facts">
            <div>
              <dt>위험도</dt>
              <dd>${App.reviewText(c.risk)}</dd>
            </div>
            <div>
              <dt>자료</dt>
              <dd>${App.reviewText(c.evidence)}</dd>
            </div>
            <div>
              <dt>검토 결정</dt>
              <dd>${App.reviewText(c.human_decision)}</dd>
            </div>
          </dl>
        </section>
        <section class="detail-section">
          <div class="detail-section-title"><h2>검증 결과</h2></div>
          ${App.controlSummary(c.control_checks)
            .map(
              (x) =>
                /* HTML */ `<div class="detail-check">
                  <span class="${x.passed === false ? "check-warning" : ""}"
                    >${x.passed === null ? "—" : x.passed ? "✓" : "!"}</span
                  >
                  <div>
                    <strong>${App.esc(x.label)}</strong>
                    <p>${App.esc(x.message)}</p>
                  </div>
                </div>`,
            )
            .join("") || '<p class="detail-muted">검증 결과가 없습니다.</p>'}
        </section>
      </aside>
    </div>`;
  };

  App.evidenceDocuments = function evidenceDocuments(c) {
    return (c?.evidence_links || []).filter((doc) => {
      const file = App.state.dataset?.files?.find((item) => item.file_id === doc.file_id);
      const category = doc.category || file?.category;
      if (category) return category !== "Ledger";
      const isLedgerSource = (c.transactions || []).some(
        (transaction) => doc.file_id && transaction.source?.file_id === doc.file_id,
      );
      return !isLedgerSource && !/원장/.test(doc.name || "");
    });
  };

  App.detailEvidence = function detailEvidence(c) {
    const links = App.evidenceDocuments(c),
      doc = links[App.state.selectedDoc];
    return /* HTML */ `<div class="case-evidence-grid">
      <aside class="detail-section">
        <div class="detail-section-title">
          <h2>근거자료</h2>
          <span class="detail-muted">${links.length}개</span>
        </div>
        <div class="case-document-list">
          ${links
            .map(
              (d, i) =>
                /* HTML */ `<button
                  class="case-document ${App.state.selectedDoc === i ? "selected" : ""}"
                  data-doc="${i}"
                  aria-pressed="${App.state.selectedDoc === i}"
                >
                  <span>${App.esc(d.kind)}</span><strong>${App.esc(d.name)}</strong
                  ><small
                    >${App.esc(
                      d.references?.map((r) => r.summary).join(" · ") || d.link_reason,
                    )}</small
                  >
                </button>`,
            )
            .join("") || '<p class="detail-muted">연결된 자료가 없습니다.</p>'}
        </div>
      </aside>
      <section class="detail-section case-reader">
        ${doc
          ? /* HTML */ `<div class="case-reader-heading">
                <div>
                  <span class="detail-muted">원문 확인</span>
                  <h2>${App.esc(doc.name)}</h2>
                </div>
                ${doc.page_count
                  ? /* HTML */ `<select id="preview-page" aria-label="증빙 페이지">
                      ${Array.from(
                        {
                          length: doc.page_count,
                        },
                        (_, i) =>
                          /* HTML */ `<option
                            value="${i + 1}"
                            ${App.state.previewPage === i + 1 ? "selected" : ""}
                          >
                            ${i + 1} / ${doc.page_count} 페이지
                          </option>`,
                      ).join("")}
                    </select>`
                  : ""}
              </div>
              <div class="case-reader-text">
                ${App.esc(
                  App.state.pageError ||
                    App.state.pageText ||
                    (doc.kind === "XLSX"
                      ? "원장 거래 탭 또는 원본 Excel에서 확인하세요."
                      : "원문 자료가 제공되지 않았습니다."),
                )}
              </div>
              <div class="case-reader-footer">
                ${App.fileUrl(doc.content_url)
                  ? /* HTML */ `<a
                      href="${App.esc(App.fileUrl(doc.content_url))}"
                      class="original-link"
                      target="_blank"
                      rel="noopener"
                      >원본 ${App.esc(doc.kind)} 열기 ↗</a
                    >`
                  : ""}
              </div> `
          : '<p class="detail-muted">왼쪽에서 근거자료를 선택하세요.</p>'}
      </section>
    </div>`;
  };

  App.detailHistory = function detailHistory(c) {
    const history = App.state.latest?.version_history || c.version_history || [];
    return /* HTML */ `<section class="detail-section">
        <div class="detail-section-title"><h2>결과 변경 이력</h2></div>
        <div class="case-history">
          ${history
            .map(
              (v) =>
                /* HTML */ `<div>
                  <span>v${v.case_version}</span>
                  <div>
                    <strong>${App.esc(v.reason)}</strong><small>${App.date(v.created_at)}</small>
                  </div>
                  ${App.reviewText(v.human_decision)}
                </div>`,
            )
            .join("") || '<p class="detail-muted">변경 이력이 없습니다.</p>'}
        </div>
      </section>
      <section class="detail-section">
        <div class="detail-section-title"><h2>회계사 검토 기록</h2></div>
        ${c.human_review
          ? /* HTML */ `<dl class="detail-facts">
                <div>
                  <dt>결정</dt>
                  <dd>${App.reviewText(c.human_review.decision)}</dd>
                </div>
                <div>
                  <dt>검토일</dt>
                  <dd>${App.date(c.human_review.decided_at)}</dd>
                </div>
                <div>
                  <dt>검토자</dt>
                  <dd>${App.esc(c.human_review.reviewer_id)}</dd>
                </div>
              </dl>
              <p class="detail-opinion">
                ${App.esc(c.human_review.memo || "기록된 메모가 없습니다.")}
              </p>`
          : '<p class="detail-muted">이 버전에 기록된 회계사 결정이 없습니다.</p>'}
        <details class="detail-disclosure">
          <summary>결과 식별 정보</summary>
          <p>실행 ${App.esc(c.run_id)} · 사례 ${App.esc(c.case_id)} · 버전 ${c.case_version}</p>
        </details>
      </section>`;
  };

  App.detail = function detail() {
    const c = App.state.detail;
    if (!c) return App.noResults("검토 결과가 없습니다", "목록에서 결과를 선택하세요.");
    const old = App.state.latest && c.case_version !== App.state.latest.case_version,
      tabs = [
        ["overview", "검토 요약"],
        ["ledger", "원장 거래"],
        ["evidence", "근거자료"],
        ["history", "검토 기록"],
      ];
    return /* HTML */ `<article class="case-detail">
      <a class="back" href="${App.link("cases")}">← 결산검토 목록</a>
      <header class="case-title">
        <div>
          <p>${App.esc(c.issue)}</p>
          <h1>${App.esc(c.customer_name)}</h1>
          <div class="case-title-state">
            ${App.reviewText(c.status)}${old
              ? '<span class="detail-muted">이전 버전 열람</span>'
              : ""}
          </div>
        </div>
        <div class="case-version">
          <label for="case-version">결과 버전</label
          ><select id="case-version">
            ${(App.state.latest?.version_history || c.version_history || [])
              .map(
                (v) =>
                  /* HTML */ `<option
                    value="${v.case_version}"
                    ${v.case_version === c.case_version ? "selected" : ""}
                  >
                    v${v.case_version}${App.state.latest?.case_version === v.case_version
                      ? " · 최신"
                      : ""}
                  </option>`,
              )
              .join("")}
          </select>
        </div>
      </header>
      <div class="case-key-figures">
        <div>
          <span>거래 합계</span
          ><strong>${App.money(c.transaction_amount_krw)}<small>원</small></strong>
        </div>
        <div>
          <span>조정 후보</span
          ><strong
            >${App.money(c.adjustment_amount_krw)}${c.adjustment_amount_krw !== null
              ? "<small>원</small>"
              : ""}</strong
          >
        </div>
        <div>
          <span>연결 거래</span
          ><strong
            >${App.money(c.linked_transaction_count ?? c.transactions.length)}<small
              >건</small
            ></strong
          >
        </div>
      </div>
      ${c.missing_items.length
        ? /* HTML */ `<div class="case-missing">
            <strong>추가자료가 필요합니다</strong>
            <p>${c.missing_items.map(App.esc).join(" · ")}</p>
          </div>`
        : ""}${App.state.job
        ? /* HTML */ `<div
            class="notice ${App.state.job.status === "Failed" ? "error" : "info"}"
            role="status"
          >
            <strong
              >${App.state.job.status === "Failed"
                ? "재평가 실패"
                : App.state.job.status === "Completed"
                  ? "재평가 완료"
                  : "재평가 진행 중"}</strong
            >${App.esc(
              App.state.job.error?.message || "완료 후 새 버전의 결과를 확인할 수 있습니다.",
            )}
          </div>`
        : ""}
      <nav class="case-tabs" aria-label="상세 정보">
        ${tabs
          .map(
            ([key, label]) =>
              /* HTML */ `<button
                class="${App.ui.detailTab === key ? "active" : ""}"
                data-detail-tab="${key}"
                aria-current="${App.ui.detailTab === key ? "page" : "false"}"
              >
                ${label}${key === "ledger"
                  ? ` <span>${c.transactions.length}</span>`
                  : key === "evidence"
                    ? ` <span>${App.evidenceDocuments(c).length}</span>`
                    : ""}
              </button>`,
          )
          .join("")}
      </nav>
      <div class="case-tab-content">
        ${App.ui.detailTab === "overview"
          ? App.detailOverview(c)
          : App.ui.detailTab === "ledger"
            ? /* HTML */ `<section class="detail-section">
                <div class="detail-section-title">
                  <h2>검토에 연결된 원장 거래</h2>
                  <span class="detail-muted">${c.transactions.length}건</span>
                </div>
                ${App.ledgerTable(c.transactions)}
              </section>`
            : App.ui.detailTab === "evidence"
              ? App.detailEvidence(c)
              : App.detailHistory(c)}
      </div>
      <div class="case-actions">
        <p>
          ${c.status === "Closed"
            ? "근거 확인 후 검토를 완료한 건입니다."
            : c.status === "Pending"
              ? "자료를 확보한 뒤 다시 검토하세요."
              : "근거를 확인한 뒤 검토의견을 결정하세요."}
        </p>
        <div class="actions">
          ${App.has("AddEvidence")
            ? /* HTML */ `<button data-action="upload" ${App.state.busy ? "disabled" : ""}>
                자료 추가
              </button>`
            : ""}${App.has("CreateRequest")
            ? /* HTML */ `<button data-action="request" ${App.state.busy ? "disabled" : ""}>
                추가자료 요청
              </button>`
            : ""}${App.has("Reject")
            ? /* HTML */ `<button
                class="danger"
                data-action="reject"
                ${App.state.busy ? "disabled" : ""}
              >
                반려
              </button>`
            : ""}${App.has("Approve")
            ? /* HTML */ `<button
                class="primary"
                data-action="approve"
                ${App.state.busy ? "disabled" : ""}
              >
                검토의견 승인
              </button>`
            : ""}
        </div>
      </div>
    </article>`;
  };
})();
