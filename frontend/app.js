// Application entry: event wiring and initial data load.
(() => {
  "use strict";
  const App = window.ATECH_APP;
  document.addEventListener("click", async (e) => {
    const selectCell = e.target.closest(".select-cell");
    if (selectCell) {
      // 고르기 칸은 선택만 한다 (행을 열지 않음). 칸 여백을 눌러도 체크박스를 토글
      const box = selectCell.querySelector("input");
      if (e.target !== box) box.click();
      return;
    }
    // 플래그 색 고르기 창은 바깥을 누르면 닫는다
    if (App.ui.flagMenu && !e.target.closest(".flag-cell")) {
      App.ui.flagMenu = null;
      App.render();
    }
    // 결산검토 목록의 플래그 칸은 행을 열지 않는다 (플래그 단추만)
    if (e.target.closest(".flag-cell") && !e.target.closest("button")) return;
    const t = e.target.closest(
      "button,[data-case],[data-project],[data-row-project],[data-filter-go],#initial-upload-zone",
    );
    if (!t || t.disabled || App.state.busy) return;
    try {
      if (t.dataset.action === "remove-staged") {
        App.state.files.splice(Number(t.dataset.index), 1);
        App.renderStaged();
        return;
      }
      if (t.dataset.action === "clear-staged") {
        // 선택만 비운다 (아직 서버에 올리기 전이라 지울 것이 없다). 다시 처음 놓기 화면으로
        App.state.files = [];
        App.renderStaged();
        return;
      }
      if (t.id === "initial-upload-zone") {
        // 상자 안 목록을 누를 때는 파일 창을 열지 않는다
        if (!e.target.closest(".staged-box")) App.query("#initial-file-input").click();
        return;
      }
      if (t.dataset.action) {
        await App.action(t.dataset.action);
        return;
      }
      if (t.dataset.caseSort) {
        const sort = App.ui.caseSort,
          key = t.dataset.caseSort;
        App.ui.caseSort =
          sort.key === key
            ? { key, desc: !sort.desc }
            : { key, desc: ["amount", "reason"].includes(key) };
        App.state.casePage = 1;
        await App.loadPage({ navigation: true, background: true });
        return;
      }
      if (t.dataset.ledgerSort) {
        // Case 상세 원장 거래: 화면에서 정렬하고 첫 쪽으로. 금액은 처음 누르면 큰 것부터
        const sort = App.caseLedgerSort(),
          key = t.dataset.ledgerSort;
        App.ui.caseLedgerSort =
          sort.key === key ? { key, desc: !sort.desc } : { key, desc: key === "amount" };
        App.ui.caseLedgerPage = 1;
        App.render();
        return;
      }
      if (t.dataset.flagOpen) {
        App.ui.flagMenu = App.ui.flagMenu === t.dataset.flagOpen ? null : t.dataset.flagOpen;
        App.render();
        return;
      }
      if (t.dataset.flagCase) {
        await App.setFlag(t.dataset.flagCase, t.dataset.setFlag || null);
        return;
      }
      if (t.dataset.case) {
        await App.showCase(t.dataset.case);
        return;
      }
      if (t.dataset.moveSelected) {
        await App.moveProjects([...App.ui.selectedProjects], t.dataset.moveSelected === "true");
        return;
      }
      if (t.dataset.docTab) {
        App.ui.docTab = t.dataset.docTab;
        App.render();
        return;
      }
      if (t.dataset.projectTab) {
        App.ui.selectedProjects.clear();
        App.ui.projectTab = t.dataset.projectTab;
        App.render();
        return;
      }
      if (t.dataset.sort) {
        const sort = App.ui.projectSort;
        App.ui.projectSort =
          sort.key === t.dataset.sort
            ? { key: sort.key, desc: !sort.desc }
            : { key: t.dataset.sort, desc: ["updated", "review"].includes(t.dataset.sort) };
        App.render();
        return;
      }
      if (t.dataset.rowProject) {
        // 행을 누르면 프로젝트가 열린다. 고르기는 맨 앞 체크박스 칸에서만
        location.hash = "#p/" + encodeURIComponent(t.dataset.rowProject);
        return;
      }
      if (t.dataset.project) {
        location.hash = "#p/" + encodeURIComponent(t.dataset.project);
        return;
      }
      if (t.dataset.detailTab) {
        App.ui.detailTab = t.dataset.detailTab;
        App.render();
        return;
      }
      if (t.dataset.filterGo !== undefined) {
        // 요약에서 목록의 한 필터로 바로 간다 (예: 정상 계약 보기)
        e.preventDefault();
        App.state.filter = t.dataset.filterGo;
        App.state.casePage = 1;
        location.hash = App.link("cases");
        return;
      }
      if (t.dataset.filter !== undefined) {
        App.state.filter = t.dataset.filter;
        App.state.casePage = 1;
        await App.loadPage({
          navigation: true,
          background: true,
        });
        return;
      }
      if (t.dataset.page === "caseLedger") {
        App.ui.caseLedgerPage = Number(t.dataset.value);
        App.render();
        return;
      }
      if (t.dataset.page) {
        App.state[
          {
            cases: "casePage",
            ledgers: "ledgerPage",
            requests: "requestPage",
          }[t.dataset.page]
        ] = Number(t.dataset.value);
        await App.loadPage({
          navigation: true,
          background: true,
        });
        return;
      }
      if (t.dataset.doc !== undefined) {
        App.state.selectedDoc = Number(t.dataset.doc);
        App.state.previewPage =
          App.evidenceDocuments(App.state.detail)[App.state.selectedDoc]?.references?.[0]
            ?.page_number || 1;
        await App.loadEvidence();
        App.render();
        return;
      }
      if (t.dataset.requestCase) {
        const r = App.state.requests.find((r) => r.request_id === t.dataset.requestCase);
        await App.showCase(r.case_id, r.run_id);
        return;
      }
      if (t.dataset.copy) {
        const r = App.state.requests.find((r) => r.request_id === t.dataset.copy);
        await App.copyRequest(r.customer_name, r.required_items, r.reason);
        return;
      }
      if (t.dataset.received) {
        App.ui.receivedRequest = t.dataset.received;
        await App.action("received-request");
        return;
      }
      if (t.dataset.sent) {
        const offset = new Date().getTimezoneOffset() * 60000;
        App.modal(
          "발송 완료 기록",
          /* HTML */ `<p class="description">외부에서 실제 발송한 시각을 기록하세요.</p>
            <label for="sent-at">발송 시각</label
            ><input
              id="sent-at"
              type="datetime-local"
              value="${new Date(Date.now() - offset).toISOString().slice(0, 16)}"
            /><label for="sent-note">기록 메모</label><textarea id="sent-note"></textarea>`,
          '<button class="primary" data-action="save-sent">기록 저장</button>',
          {
            requestId: t.dataset.sent,
          },
        );
      }
    } catch (err) {
      App.state.error = err;
      App.render();
    }
  });

  document.addEventListener("input", (e) => {
    if (["reviewer-memo", "reviewer-adjustment"].includes(e.target.id) && App.state.detail) {
      const draft = ((App.ui.reviewDraft ||= {})[App.state.detail.case_id] ||= {});
      if (e.target.id === "reviewer-memo") draft.memo = e.target.value;
      else draft.amount = App.parseAmount(e.target.value);
      const state = App.query("#review-save-state");
      if (state) state.textContent = "";
    }
    if (["project-client", "project-closing"].includes(e.target.id))
      App.ui.newProject = App.newProjectForm();
    if (e.target.id === "project-closing") {
      App.query("#closing-warning").textContent = App.closingDateWarning(e.target.value);
    }
    if (e.target.id === "case-search") {
      App.state.search = e.target.value;
      clearTimeout(App.ui.searchTimer);
      App.ui.searchTimer = setTimeout(async () => {
        const value = App.state.search;
        App.state.casePage = 1;
        await App.loadPage({
          navigation: true,
          background: true,
        });
        const input = App.query("#case-search");
        if (input) {
          input.focus();
          input.setSelectionRange(value.length, value.length);
        }
      }, 350);
    }
  });

  document.addEventListener("change", async (e) => {
    try {
      if (["reviewer-memo", "reviewer-adjustment"].includes(e.target.id)) {
        if (e.target.id === "reviewer-adjustment") {
          const v = App.parseAmount(e.target.value);
          e.target.value = v === null ? "" : App.money(v);
        }
        await App.saveReview();
        return;
      }
      if (e.target.dataset.selectProject) {
        const id = e.target.dataset.selectProject;
        if (e.target.checked) App.ui.selectedProjects.add(id);
        else App.ui.selectedProjects.delete(id);
        App.render();
      }
      if (e.target.id === "select-all-projects") {
        App.ui.selectedProjects.clear();
        if (e.target.checked)
          App.sortedProjects().forEach((p) => App.ui.selectedProjects.add(p.dataset_id));
        App.render();
      }
      if (e.target.id === "run-picker") {
        // 회차를 바꾸면 같은 탭의 그 회차 주소로 (최신 회차는 회차 없는 주소)
        const tab = App.route().name === "case" ? "cases" : App.route().name;
        App.state.casePage = 1;
        location.hash = App.link(
          tab,
          null,
          e.target.value === App.latestRunId() ? null : e.target.value,
        );
      }
      if (e.target.id === "ledger-type") {
        App.state.ledgerType = e.target.value;
        App.state.ledgerPage = 1;
        await App.loadPage();
      }

      if (e.target.id === "preview-page") {
        App.state.previewPage = Number(e.target.value);
        await App.loadEvidence();
        App.render();
      }
    } catch (err) {
      App.state.error = err;
      App.render();
    }
  });

  App.query("#evidence-input").onchange = (e) => {
    App.stageFiles(e.target.files);
    e.target.value = "";
  };

  App.query("#folder-input").onchange = (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    App.initialUpload(files);
  };

  App.query("#initial-file-input").onchange = (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    if (App.ui.modalContext?.initialUpload) {
      App.state.files.push(...files);
      App.renderStaged();
    } else App.initialUpload(files);
  };

  document.addEventListener("dragover", (e) => {
    const zone = e.target.closest("#initial-upload-zone");
    if (zone) {
      e.preventDefault();
      zone.classList.add("dragging");
    }
  });

  document.addEventListener("dragleave", (e) => {
    const zone = e.target.closest("#initial-upload-zone");
    if (zone && !zone.contains(e.relatedTarget)) zone.classList.remove("dragging");
  });

  document.addEventListener("drop", (e) => {
    const zone = e.target.closest("#initial-upload-zone");
    if (zone) {
      e.preventDefault();
      zone.classList.remove("dragging");
      const files = [...e.dataTransfer.files].filter((f) => f.size > 0);
      if (files.length) App.initialUpload(files);
      else App.toast("폴더는 자료 폴더 선택 버튼으로 등록하세요.");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.target.id === "initial-upload-zone" && ["Enter", " "].includes(e.key)) {
      e.preventDefault();
      App.query("#initial-file-input").click();
    }
  });

  document.addEventListener("dragover", (e) => {
    if (e.target.closest("#upload-zone")) e.preventDefault();
  });

  document.addEventListener("drop", (e) => {
    if (e.target.closest("#upload-zone")) {
      e.preventDefault();
      App.stageFiles(e.dataTransfer.files);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.target.id === "upload-zone" && ["Enter", " "].includes(e.key)) {
      e.preventDefault();
      App.query("#evidence-input").click();
    }
  });

  App.query("#modal").addEventListener("cancel", (e) => {
    if (App.state.busy) e.preventDefault();
  });

  window.addEventListener("hashchange", () => {
    App.ui.detailTab = "calc";
    App.state.selectedDoc = 0;
    App.state.previewPage = 1;
    App.loadPage({
      navigation: true,
    });
    window.scrollTo({
      top: 0,
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden)
      App.loadPage({
        background: true,
      });
    else App.stopPoll();
  });

  App.loadPage();
})();
