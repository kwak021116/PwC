// Application entry: event wiring and initial data load.
(() => {
  "use strict";
  const App = window.ATECH_APP;
  document.addEventListener("click", async (e) => {
    const t = e.target.closest("button,[data-case],#initial-upload-zone");
    if (!t || t.disabled || App.state.busy) return;
    try {
      if (t.dataset.action === "remove-staged") {
        App.state.files.splice(Number(t.dataset.index), 1);
        App.renderStaged();
        return;
      }
      if (t.id === "initial-upload-zone") {
        App.query("#initial-file-input").click();
        return;
      }
      if (t.dataset.action) {
        await App.action(t.dataset.action);
        return;
      }
      if (t.dataset.case) {
        await App.showCase(
          t.dataset.case,
          App.route().name === "dashboard" ? App.ui.dashboardRun?.run_id : App.state.runId,
        );
        return;
      }
      if (t.dataset.detailTab) {
        App.ui.detailTab = t.dataset.detailTab;
        App.render();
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
        const r = App.state.requests.find((r) => r.request_id === t.dataset.copy),
          text =
            "추가자료 요청" +
            ` · ${r.request_id}\n대상: ${r.case_id}\n필요 자료: ${r.required_items.join(" · ")}\n사유: ${r.reason}`;
        try {
          await navigator.clipboard.writeText(text);
          App.toast("요청서를 복사했습니다.");
        } catch {
          App.modal(
            "요청서 복사",
            /* HTML */ `<textarea id="copy-text">${App.esc(text)}</textarea>`,
          );
          App.query("#copy-text").select();
        }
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
      if (e.target.id === "run-picker") {
        App.state.runId = e.target.value;
        App.state.casePage = 1;
        App.state.version = null;
        App.state.job = null;
        App.remember();
        await App.loadPage();
      }
      if (e.target.id === "ledger-type") {
        App.state.ledgerType = e.target.value;
        App.state.ledgerPage = 1;
        await App.loadPage();
      }
      if (e.target.id === "case-version") {
        App.state.version = Number(e.target.value);
        App.state.selectedDoc = 0;
        App.state.previewPage = 1;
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

  App.query("#reset-demo").onclick = () => App.action("reset");

  window.addEventListener("resize", App.alignCaseColumns);

  window.addEventListener("hashchange", () => {
    App.ui.detailTab = "overview";
    App.state.version = null;
    App.state.selectedDoc = 0;
    App.state.previewPage = 1;
    App.state.job = null;
    App.loadPage({
      navigation: true,
    });
    window.scrollTo({
      top: 0,
    });
  });

  window.addEventListener("storage", (e) => {
    if (
      App.config.mode === "mock" &&
      e.key === window.ATECH_MOCK_API.storageKey &&
      !App.state.busy &&
      !App.query("#modal").open
    )
      App.loadPage({
        background: true,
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
