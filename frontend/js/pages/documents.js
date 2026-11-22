// Shared application module: pages/documents.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  // 입력 자료 분류: 분석(0번 시트 역할, 1번 문서 종류)이 정한 값. 분석 전이거나 모르면 업로드 종류로
  App.fileGroupOrder = [
    ["원장", ["sales_ledger", "expense_ledger"]],
    ["재무요약 · 대사 자료", ["reconciliation"]],
    ["계약서", ["contract"]],
    ["이행 증빙", ["evidence"]],
    ["회계정책 · 공통 문서", ["policy"]],
    ["기타", ["summary", "other", "unused"]],
  ];
  App.fileGroups = function fileGroups(files) {
    const roles = App.state.run?.file_roles || {},
      role = (f) =>
        roles[f.name.normalize("NFC")] ||
        (f.category === "Ledger" ? "ledger-upload" : "document-upload");
    const groups = [
      ...App.fileGroupOrder,
      ["정형 자료", ["ledger-upload"]],
      ["문서", ["document-upload"]],
    ];
    return groups
      .map(([label, keys]) => [label, files.filter((f) => keys.includes(role(f)))])
      .concat([["기타", files.filter((f) => !groups.some(([, keys]) => keys.includes(role(f))))]])
      .filter(([, list]) => list.length)
      .reduce((out, [label, list]) => {
        const same = out.find(([l]) => l === label);
        if (same) same[1].push(...list);
        else out.push([label, list]);
        return out;
      }, []);
  };
  // 한 줄 = 파일 하나 (등록 자료 목록과 같은 줄 모양): 종류 · 파일명 · 페이지 · 원본 열기
  App.documentRow = (f) =>
    /* HTML */ `<div>
      <span>${App.esc(f.kind)}</span><strong>${App.esc(f.name)}</strong
      ><small>${f.page_count ? f.page_count + "페이지" : ""}</small>${App.fileUrl(f.content_url)
        ? /* HTML */ `<a
            class="original-link"
            href="${App.esc(App.fileUrl(f.content_url))}"
            target="_blank"
            rel="noopener"
            >원본 열기 ↗</a
          >`
        : ""}
    </div>`;

  App.documents = function documents() {
    if (App.state.run?.status !== "Completed") {
      return (
        App.heading("원장 · 증빙자료", "등록 자료와 정규화 원장을 확인합니다.") + App.notReady()
      );
    }
    const files = App.state.dataset?.files || [],
      tab = App.ui.docTab || "files";
    // 프로젝트 목록의 업무함·보관함과 같은 탭: 입력 자료 / 원장 미리보기
    return (
      App.heading("원장 · 증빙자료", "등록 자료와 정규화 원장을 확인합니다.") +
      /* HTML */ `<section class="panel">
        <div class="toolbar">
          <div class="filters">
            ${[
              ["files", `입력 자료 ${files.length}`],
              ["ledger", "원장 미리보기"],
            ]
              .map(
                ([value, label]) =>
                  /* HTML */ `<button
                    class="filter ${tab === value ? "active" : ""}"
                    data-doc-tab="${value}"
                  >
                    ${label}
                  </button>`,
              )
              .join("")}
          </div>
          ${tab === "ledger"
            ? /* HTML */ `<select id="ledger-type" aria-label="원장 종류">
                <option value="sales" ${App.state.ledgerType === "sales" ? "selected" : ""}>
                  매출원장
                </option>
                <option value="expenses" ${App.state.ledgerType === "expenses" ? "selected" : ""}>
                  비용원장
                </option>
              </select>`
            : ""}
        </div>
        ${tab === "files"
          ? App.fileGroups(files)
              .map(
                ([label, list]) =>
                  /* HTML */ `<div class="file-group">
                    <h3>${App.esc(label)} <span class="muted">${list.length}</span></h3>
                    <div class="registered-files">${list.map(App.documentRow).join("")}</div>
                  </div>`,
              )
              .join("") || "<p>등록 자료가 없습니다.</p>"
          : App.ledgerTable(App.state.ledgers) +
            App.pager(App.state.ledgerPage, App.state.ledgerTotal, 50, "ledgers")}
      </section>` +
      (tab === "files" ? App.financialOverview() : "")
    );
  };
})();
