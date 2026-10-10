// Shared application module: pages/documents.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.documents = function documents() {
    if (App.state.run?.status !== "Completed") {
      return (
        App.heading("원장 · 증빙자료", "등록 자료와 정규화 원장을 확인합니다.") +
        App.noResults(
          "완료된 검토 결과가 없습니다",
          "결산검토 업로드에서 자료를 등록하고 검토를 진행하세요.",
          '<a href="#upload" class="original-link">결산검토 업로드 →</a>',
        )
      );
    }
    const files = App.state.dataset?.files || [];
    return (
      App.heading("원장 · 증빙자료", "등록 자료와 정규화 원장을 확인합니다.") +
      /* HTML */ `<section class="panel">
          <div class="panel-heading">
            <h2>입력 자료 목록</h2>
            <span class="badge">${files.length}개</span>
          </div>
          <div class="document-grid">
            ${files
              .map(
                (f) =>
                  /* HTML */ `<div class="document-card">
                    <div class="doc-icon">
                      ${App.esc(f.kind)}${f.parse_status && f.parse_status !== "Completed"
                        ? " · " + App.badge(f.parse_status)
                        : ""}
                    </div>
                    <strong>${App.esc(f.name)}</strong
                    ><small>${f.page_count ? f.page_count + "페이지" : App.esc(f.category)}</small
                    >${App.fileUrl(f.content_url)
                      ? /* HTML */ `<a
                          href="${App.esc(App.fileUrl(f.content_url))}"
                          target="_blank"
                          rel="noopener"
                          >원본 열기 ↗</a
                        >`
                      : "<small>원본 파일 URL 미제공</small>"}
                  </div>`,
              )
              .join("") || "<p>등록 자료가 없습니다.</p>"}
          </div>
        </section>
        <section class="panel">
          <div class="panel-heading">
            <h2>전체 원장 미리보기</h2>
            <select id="ledger-type" aria-label="원장 종류">
              <option value="sales" ${App.state.ledgerType === "sales" ? "selected" : ""}>
                매출원장
              </option>
              <option value="expenses" ${App.state.ledgerType === "expenses" ? "selected" : ""}>
                비용원장
              </option>
            </select>
          </div>
          ${App.ledgerTable(App.state.ledgers)}${App.pager(
            App.state.ledgerPage,
            App.state.ledgerTotal,
            50,
            "ledgers",
          )}
        </section>`
    );
  };
})();
