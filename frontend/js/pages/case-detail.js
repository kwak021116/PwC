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
  // 줄바꿈을 살리는 글 칸(white-space: pre-line)은 코드 들여쓰기가 글에 섞이지 않게 문자열로 붙인다
  App.paragraph = (className, text) => '<p class="' + className + '">' + App.esc(text) + "</p>";
  // 조항 본문 표시: 글자는 그대로 두고 [B9] 같은 문단 번호와 ⑴⑵ 같은 항목 앞에서만 줄을 나눈다
  // 사례 제목이 비어 있으면(표시용 대체): 출처 파일명 -> 쟁점 앞 30자. DB 값은 그대로.
  App.caseTitleMissing = (r) => !r.title || /^\s*\(제목 없음\)\s*$/.test(r.title);
  App.caseTitle = (r) => {
    if (!App.caseTitleMissing(r)) return r.title;
    const f = String(r.출처_파일 || "").split(/[\/]/).pop().replace(/\.[A-Za-z0-9]+$/, "");
    if (f) return "출처: " + f;
    const q = String(r.쟁점 || "").trim();
    return q ? (q.length > 30 ? q.slice(0, 30) + "…" : q) : r.id;
  };
  App.clauseBody = (text) => {
    const paras = String(text || "")
      .split(/\s+(?=\[[A-Z]{0,2}\d+[A-Z]?\])/)
      .filter((t) => t.trim());
    return (
      '<div class="clause-body">' +
      paras
        .map((t) => {
          const m = t.match(/^\[([^\]]+)\]\s*([\s\S]*)$/);
          const parts = (m ? m[2] : t).split(/\s*(?=[⑴-⒇])/).filter((x) => x.trim());
          const lead = parts.length && !/^[⑴-⒇]/.test(parts[0]) ? parts.shift() : "";
          return (
            '<div class="clause-para">' +
            (m ? "<b>[" + App.esc(m[1]) + "]</b> " : "") +
            App.esc(lead) +
            parts.map((x) => '<div class="clause-item">' + App.esc(x) + "</div>").join("") +
            "</div>"
          );
        })
        .join("") +
      "</div>"
    );
  };

  // 의견은 접지 않고 전부 보인다: 회계사 검토 칸이 바로 아래라 읽고 바로 결정 (docs/회계사-검토-흐름.md 5)
  App.opinionBlock = (text) => App.paragraph("detail-opinion", text);

  // AI 검토의견·조정 후보는 고정. 회계사는 아래 메모와 조정 금액만 적는다 (검토 완료 전까지, 칸을 벗어나면 임시 저장).
  // 입력 중인 값은 다시 그려도 남게 App.ui.reviewDraft에
  App.reviewDraftOf = (c) => (App.ui.reviewDraft ||= {})[c.case_id] || {};
  App.reviewerValues = function reviewerValues(c) {
    const draft = App.reviewDraftOf(c);
    return {
      memo: draft.memo ?? c.reviewer_memo ?? "",
      amount:
        draft.amount !== undefined
          ? draft.amount
          : c.reviewer_adjustment_krw !== undefined
            ? c.reviewer_adjustment_krw
            : c.adjustment_amount_krw,
    };
  };
  App.parseAmount = (text) => {
    const digits = String(text).replace(/[^0-9-]/g, "");
    return digits === "" || digits === "-" ? null : Number(digits);
  };
  App.reviewerOpinion = function reviewerOpinion(c) {
    const { memo, amount } = App.reviewerValues(c),
      editable = c.stage !== "Done" && App.has("Approve");
    return /* HTML */ `<div>
      <div class="detail-section-title">
        <h2>회계사 검토</h2>
        <span class="detail-muted">메모 · 조정 금액</span>
      </div>
      ${editable
        ? /* HTML */ `<textarea
              id="reviewer-memo"
              class="memo-editor"
              aria-label="회계사 메모"
              maxlength="2000"
              placeholder="AI 의견에 대한 판단, 확인한 근거, 다르게 본 점을 적습니다."
            >
${App.esc(memo)}</textarea
            >
            <div class="adjustment-row">
              <label for="reviewer-adjustment">조정 금액</label
              ><input
                id="reviewer-adjustment"
                inputmode="numeric"
                value="${amount === null ? "" : App.money(amount)}"
                placeholder="미산정"
              /><span>원</span>
              <small>조정이 필요 없으면 0</small>
            </div>
            <p class="detail-muted" id="review-save-state"></p>`
        : /* HTML */ `${App.paragraph("detail-opinion", memo || "남긴 메모가 없습니다.")}
            <div class="adjustment-row">
              <span class="adjustment-label"
                >${c.stage === "Done" ? "확정 조정 금액" : "조정 금액"}</span
              ><strong>${amount === null ? "미산정" : `${App.money(amount)}원`}</strong>
            </div>`}
    </div>`;
  };

  // 금액 산정: AI 조정 후보가 어떻게 나왔는지. 설명은 회계 쟁점 글(단계별 설명은 2번이 80자로 잘라 저장해 쓰지 않음),
  // 단계는 근거 거래 → 계산 → 결과 순
  App.calcOperations = {
    sum_transactions: "거래 합계",
    multiply: "곱하기",
    subtract: "빼기",
    add: "더하기",
    divide: "나누기",
  };
  App.calcValue = (v) => {
    const n = Number(v);
    return Number.isFinite(n) && Math.abs(n) >= 1 ? App.money(n) : App.esc(String(v));
  };
  App.detailCalc = function detailCalc(c) {
    const steps = c.calculations?.length ? c.calculations : c.calculation ? [c.calculation] : [],
      formula = steps.find((x) => x.formula)?.formula,
      summary =
        c.accounting_issue ||
        (steps[0]?.status === "Skipped" ? "" : steps[0]?.explanation || "").replace(
          /\s*·\s*수정 금액$/,
          "",
        );
    if (!steps.length)
      return /* HTML */ `<section class="detail-section">
        <div class="detail-section-title"><h2>금액 산정</h2></div>
        <p class="detail-muted">AI가 계산한 조정 금액이 없습니다.</p>
      </section>`;
    return /* HTML */ `<section class="detail-section">
      <div class="detail-section-title">
        <h2>금액 산정</h2>
      </div>
      ${summary ? App.paragraph("detail-opinion calc-summary", summary) : ""}
      <ol class="calc-steps">
        ${steps
          .map((x) => {
            // 단계로 다시 계산하지 못한 계산(Skipped)은 2번이 검증한 금액 한 줄: "조정 금액" + 아래 산식
            // (이름은 2번이 80자로 자른 설명이라 쓰지 않는다)
            if (x.status === "Skipped")
              return /* HTML */ `<li class="final">
                <div><strong>조정 금액</strong></div>
                <em
                  >${x.result === null || x.result === undefined
                    ? "—"
                    : `${App.money(x.result)}원`}</em
                >
              </li>`;
            const final = /수정 금액$/.test(x.explanation || ""),
              detail =
                x.operation === "sum_transactions"
                  ? `원장 거래 ${(x.source_transaction_ids || []).length}건`
                  : x.inputs?.factors
                    ? x.inputs.factors.map(App.calcValue).join(" × ")
                    : Object.entries(x.inputs || {})
                        .map(([k, v]) => `${App.esc(k)} ${App.calcValue(v)}`)
                        .join(" · ");
            return /* HTML */ `<li class="${final ? "final" : ""}">
              <div>
                <strong>${App.esc(App.calcOperations[x.operation] || x.name)}</strong>
                <small>${detail}</small>
              </div>
              <em
                >${x.result === null || x.result === undefined
                  ? "—"
                  : `${App.money(x.result)}원`}</em
              >
            </li>`;
          })
          .join("")}
      </ol>
      ${formula
        ? /* HTML */ `<div class="calc-formula">
            <span>산식</span><code>${App.esc(formula)}</code>
          </div>`
        : ""}
    </section>`;
  };

  // AI 검토의견 · 후속조치 (왼쪽 AI 영역). 회계사 메모·조정 금액·버튼은 오른쪽 패널 (App.reviewerOpinion)
  App.detailOverview = function detailOverview(c) {
    return /* HTML */ `<div class="case-summary-stack">
      <section class="detail-section">
        <div class="detail-section-title">
          <h2>AI 검토의견</h2>
          <span class="detail-muted">AI</span>
        </div>
        ${App.opinionBlock(c.review_opinion)}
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
    </div>`;
  };

  // 판단 근거: AI가 어떻게 판단했는지 (판단 값 · 판단 이유 · 검증)
  App.detailProcess = function detailProcess(c) {
    return /* HTML */ `<div class="case-process">
      <section class="detail-section">
        <div class="detail-section-title"><h2>AI 판단</h2></div>
        <dl class="detail-facts inline-facts">
          ${c.issue?.includes((c.bundle || "").replace(/^계약 /, "") || "\u0000")
            ? ""
            : /* HTML */ `<div>
                <dt>계약</dt>
                <dd>${App.esc((c.bundle || "계약 밖").replace(/^계약 /, ""))}</dd>
              </div>`}
          <div>
            <dt>위험도</dt>
            <dd>${App.reviewText(c.risk)}</dd>
          </div>
          <div>
            <dt>자료</dt>
            <dd>${App.reviewText(c.evidence)}</dd>
          </div>
        </dl>
      </section>
      ${(c.finding_assessments || []).length
        ? /* HTML */ `<section class="detail-section">
            <div class="detail-section-title"><h2>판단 이유</h2></div>
            ${c.finding_assessments
              .map((f) => App.paragraph("detail-opinion finding-rationale", f.rationale))
              .join("")}
          </section>`
        : ""}
      ${App.standardsBlock(c)}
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
    </div>`;
  };

  // 회계기준·공개 사례 근거 (RAG). 조항은 본문을 펼쳐 볼 수 있다. 4번 기준 피드백과 수정 횟수도 함께 (docs/architecture.md)
  App.standardsBlock = function standardsBlock(c) {
    const refs = c.rag_references || [],
      clauses = refs.filter((r) => r.type === "clause"),
      cases = refs.filter((r) => r.type === "case"),
      summary = refs.find((r) => r.type === "summary") || {},
      feedback = c.standards_feedback || [];
    if (!clauses.length && !cases.length && !feedback.length && !summary.error) return "";
    // 배지: 판정 + 종류 (예: "직접 · 사례"). 판정이 실패하면 "검색"
    const isDirect = (v) => v === "직접" || v === "근거";
    const badge = (v, kind) =>
      /* HTML */ `<span class="standard-badge ${isDirect(v) ? "direct" : ""}"
        >${App.esc((v || "참고") + " · " + (kind === "case" ? "사례" : "조항"))}</span
      >`;
    const clauseName = (r) =>
      r.기준서 === "개념체계" ? `개념체계 문단 ${r.문단범위}` : `K-IFRS 제${r.기준서}호 문단 ${r.문단범위}`;
    const clauseCard = (r) =>
      /* HTML */ `<div class="detail-check standard-item">
              ${badge(r.판정, "clause")}
              <div>
                <strong>${App.esc(clauseName(r))}${r.소제목 ? " · " + App.esc(r.소제목) : ""}</strong>
                ${r.이유 ? App.paragraph("", r.이유) : ""}
                ${r.본문
                  ? /* HTML */ `<details class="detail-disclosure">
                      <summary>기준서 본문</summary>
                      ${App.clauseBody(r.본문)}
                    </details>`
                  : ""}
              </div>
            </div>`;
    const caseCard = (r) => {
          // 과거 사례 카드: 쟁점 → 상황 → 결정·지적 → (펼침) 이유·근거. DB에 있는 글만 그대로, 값이 없으면 그 칸은 숨김
          const isHead = (x) => /표제부/.test(x.원문위치 || "") || /^\s*▣/.test(x.원문구절 || "");
          const quote = (x) => /* HTML */ `<blockquote class="case-quote">
            ${x.원문위치 ? `<span class="case-quote-loc">${App.esc(String(x.원문위치).replace(/^\s*PDF\s+/, ''))}</span>` : ""}
            ${App.paragraph("", x.원문구절)}
          </blockquote>`;
          const quotes = r.근거_원문 || [],
            body = quotes.filter((x) => !isHead(x)),
            head = quotes.filter(isHead);
          const section = (label, text) =>
            text ? /* HTML */ `<div class="case-sec"><h4>${label}</h4>${App.paragraph("", text)}</div>` : "";
          const why = r.판단_이유_전문 || "",
            basis = r.관련기준서 || "";
          return /* HTML */ `<div class="detail-check standard-item">
            ${badge(r.판정, "case")}
            <div>
              <strong>${App.esc(App.caseTitle(r))}</strong>${App.caseTitleMissing(r) ? '<small class="case-title-note"> 제목 미기재</small>' : ""}
              <p>${App.esc([r.유형, r.id].filter(Boolean).join(" · "))}</p>
              ${r.쟁점 ? /* HTML */ `<p class="case-issue">쟁점 · ${App.esc(r.쟁점)}</p>` : ""}
              ${r.이유 ? App.paragraph("", "AI 판정 이유 · " + r.이유) : ""}
              ${section("상황", r.사실관계_요약)} ${section("결정·지적", r.결론)}
              ${why || basis || body.length || head.length
                ? /* HTML */ `<details class="detail-disclosure">
                    <summary>이유·근거</summary>
                    ${section("이유", why)}
                    ${basis || body.length
                      ? /* HTML */ `<div class="case-sec">
                          <h4>근거${basis ? ` <span class="case-basis">${App.esc(basis)}</span>` : ""}</h4>
                          ${body.map(quote).join("")}
                        </div>`
                      : ""}
                    ${head.length
                      ? `<details class="detail-disclosure case-quote-head"><summary>문서 표제</summary>${head.map(quote).join("")}</details>`
                      : ""}
                  </details>`
                : ""}
            </div>
          </div>`;
    };
    // 정렬: 직접 사례 → 직접 조항 → 참고 사례 → 참고 조항 (판정 실패 시 "검색"은 맨 뒤). 같은 묶음 안은 검색 순위대로
    const rank = (v) => (isDirect(v) ? 0 : v === "참고" ? 1 : 2);
    const ordered = [...cases.map((r) => ({ r, kind: "case" })), ...clauses.map((r) => ({ r, kind: "clause" }))]
      .map((x, i) => ({ ...x, i }))
      .sort((x, y) => rank(x.r.판정) - rank(y.r.판정) || (x.kind === y.kind ? 0 : x.kind === "case" ? -1 : 1) || x.i - y.i);
    return /* HTML */ `<section class="detail-section standards-block">
      <div class="detail-section-title">
        <h2>회계기준·사례 근거</h2>
        <span class="detail-muted"
          >${summary.judged === undefined
            ? ""
            : summary.direct_clause_found
              ? "직접 적용 조항 있음"
              : "직접 적용 조항 없음"}${c.revisions
            ? " · 검수 피드백 반영 " +
              App.esc(c.revisions) +
              "회" +
              ((c.revision_reasons || []).length ? " (" + App.esc(c.revision_reasons.join("·")) + ")" : "")
            : ""}</span
        >
      </div>
      ${summary.error
        ? App.paragraph("detail-muted", "기준·사례 검색에 실패해 근거 없이 검토했습니다.")
        : summary.note
          ? App.paragraph("detail-muted standards-note", summary.note)
          : ""}
      ${feedback.length
        ? /* HTML */ `<div class="standards-feedback">
            <strong
              >${c.revisions ? "다시 쓴 뒤에도 남은 기준 피드백 (회계사 참고)" : "검수 단계의 기준 피드백"}</strong
            >
            <ul>
              ${feedback.map((f) => `<li>${App.esc(f)}</li>`).join("")}
            </ul>
          </div>`
        : ""}
      ${ordered
        .map((x, k) => {
          // 묶음이 바뀌는 자리마다 소제목 한 줄: "직접 근거 · 사례 (2)"
          const key = (y) => rank(y.r.판정) + y.kind,
            head = k === 0 || key(ordered[k - 1]) !== key(x);
          const n = ordered.filter((y) => key(y) === key(x)).length,
            grade = ["직접 근거", "참고", "검색 결과"][rank(x.r.판정)],
            label = `${grade} · ${x.kind === "case" ? "사례" : "기준서 조항"} (${n})`;
          return (head ? `<p class="standards-group">${App.esc(label)}</p>` : "") +
            (x.kind === "case" ? caseCard(x.r) : clauseCard(x.r));
        })
        .join("")}
    </section>`;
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
                <div class="case-reader-tools">
                  ${App.fileUrl(doc.content_url)
                    ? /* HTML */ `<a
                        href="${App.esc(App.fileUrl(doc.content_url))}"
                        class="original-link"
                        target="_blank"
                        rel="noopener"
                        >원본 ${App.esc(doc.kind)} 열기 ↗</a
                      >`
                    : ""}${doc.page_count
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
              </div>
              ${doc.kind === "PDF" && App.fileUrl(doc.content_url)
                ? /* HTML */ `<iframe
                    class="case-reader-pdf"
                    title="${App.esc(doc.name)} 원문"
                    src="${App.esc(App.fileUrl(doc.content_url))}#page=${App.state.previewPage ||
                    1}&view=FitH"
                  ></iframe>`
                : /* HTML */ `<div class="case-reader-text">
                    ${App.esc(
                      App.state.pageError ||
                        App.state.pageText ||
                        (doc.kind === "XLSX"
                          ? "원장 거래 탭 또는 원본 Excel에서 확인하세요."
                          : "원문 자료가 제공되지 않았습니다."),
                    )}
                  </div>`} `
          : '<p class="detail-muted">왼쪽에서 근거자료를 선택하세요.</p>'}
      </section>
    </div>`;
  };

  App.detailHistory = function detailHistory(c) {
    return /* HTML */ `<section class="detail-section">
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
            ${App.paragraph("detail-opinion", c.human_review.memo || "기록된 메모가 없습니다.")}`
        : '<p class="detail-muted">기록된 회계사 결정이 없습니다.</p>'}
      <details class="detail-disclosure">
        <summary>결과 식별 정보</summary>
        <p>실행 ${App.esc(c.run_id)} · 사례 ${App.esc(c.case_id)}</p>
      </details>
    </section>`;
  };

  // 원장 거래 정렬: 기본 거래일순 (머리글 화살표로 보임)
  App.caseLedgerSort = () => (App.ui.caseLedgerSort ||= { key: "date", desc: false });
  // 원장 거래 쪽 번호: 다른 Case에서 넘긴 쪽이 이 Case의 쪽 수를 넘으면 마지막 쪽으로
  // (주소·뒤로 가기로 들어오면 쪽 번호가 남아 있어 빈 표가 보이던 문제)
  App.caseLedgerPage = (c) =>
    Math.min(
      Math.max(1, App.ui.caseLedgerPage || 1),
      Math.max(1, Math.ceil(c.transactions.length / 20)),
    );

  App.detail = function detail() {
    const c = App.state.detail;
    if (!c) return App.noResults("검토 결과가 없습니다", "목록에서 결과를 선택하세요.");
    // 정상 종결 계약(2번이 이상 없다고 본 계약)은 읽기 전용: 원장 거래와 근거자료만 (의견·회계사 검토 칸 없음)
    const tabs = c.normal
        ? [
            ["ledger", "원장 거래"],
            ["evidence", "근거자료"],
          ]
        : [
            ["calc", "금액 산정"],
            ["process", "판단 근거"],
            ["ledger", "원장 거래"],
            ["evidence", "근거자료"],
            ["history", "검토 기록"],
          ],
      tab = tabs.some(([key]) => key === App.ui.detailTab) ? App.ui.detailTab : tabs[0][0];
    return /* HTML */ `<article class="case-detail">
      <a class="back" href="${App.link("cases")}">← 결산검토 목록</a>
      <header class="case-title">
        <div>
          <p class="${c.normal ? "normal-text" : ""}">${App.esc(c.issue)}</p>
          <h1>${App.esc(c.customer_name)}</h1>
          <div class="case-title-state">
            <span
              class="review-value ${{ Todo: "review", Waiting: "pending", Done: "closed" }[
                c.stage
              ] || ""}"
              >${App.esc(App.stageLabels[c.stage] || "")}</span
            >
          </div>
        </div>
      </header>
      <div class="case-layout">
        <div class="case-ai">
          <div class="case-key-figures">
            <div>
              <span>거래 합계</span
              ><strong>${App.money(c.transaction_amount_krw)}<small>원</small></strong>
            </div>
            <div>
              <span>조정 후보</span
              ><strong
                >${App.adjustmentText(c)}${c.adjustment_amount_krw !== null
                  ? "<small>원</small>"
                  : ""}</strong
              >
            </div>
          </div>
          ${c.processing_state === "Rework" && c.provisional_adjustment_amount_krw != null
            ? `<p class="detail-muted">검수 전 계산액 ${App.money(c.provisional_adjustment_amount_krw)}원 · 조정 후보 합계에서 제외</p>`
            : ""}
          ${c.missing_items.length
            ? /* HTML */ `<div class="case-missing">
                <strong>추가자료가 필요합니다</strong>
                <p>${c.missing_items.map(App.esc).join(" · ")}</p>
              </div>`
            : ""}
          ${c.normal ? "" : App.detailOverview(c)}
        </div>
        ${c.normal
          ? ""
          : /* HTML */ `<aside class="reviewer-panel" aria-label="회계사 검토">
          ${App.reviewerOpinion(c)}
          <div class="actions reviewer-actions">
            ${c.stage === "Waiting" && !App.viewingOldRun()
              ? /* HTML */ `<button data-action="received" ${App.state.busy ? "disabled" : ""}>
                  자료 받음
                </button>`
              : ""}${App.has("CreateRequest")
              ? /* HTML */ `<button data-action="request" ${App.state.busy ? "disabled" : ""}>
                  추가자료 요청
                </button>`
              : ""}${App.has("Approve")
              ? /* HTML */ `<button
                  class="primary"
                  data-action="approve"
                  ${App.state.busy ? "disabled" : ""}
                >
                  검토 완료
                </button>`
              : ""}
          </div>
        </aside>`}
        <div class="case-evidence-area">
          <nav class="case-tabs" aria-label="근거">
            ${tabs
              .map(
                ([key, label]) =>
                  /* HTML */ `<button
                    class="${tab === key ? "active" : ""}"
                    data-detail-tab="${key}"
                    aria-current="${tab === key ? "page" : "false"}"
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
            ${tab === "calc"
              ? App.detailCalc(c)
              : tab === "process"
                ? App.detailProcess(c)
                : tab === "ledger"
                  ? /* HTML */ `<section class="detail-section">
                      <div class="detail-section-title">
                        <h2>검토에 연결된 원장 거래</h2>
                        <span class="detail-muted">${c.transactions.length}건</span>
                      </div>
                      ${App.ledgerTable(
                        App.sortLedger(c.transactions, App.caseLedgerSort()).slice(
                          (App.caseLedgerPage(c) - 1) * 20,
                          App.caseLedgerPage(c) * 20,
                        ),
                        App.caseLedgerSort(),
                      )}${c.transactions.length > 20
                        ? App.pager(App.caseLedgerPage(c), c.transactions.length, 20, "caseLedger")
                        : ""}
                    </section>`
                  : tab === "evidence"
                    ? App.detailEvidence(c)
                    : App.detailHistory(c)}
          </div>
        </div>
      </div>
    </article>`;
  };
})();
