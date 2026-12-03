// Shared application module: core/actions.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.mutation = async function mutation(work) {
    if (App.state.busy) return;
    App.state.busy = true;
    const buttons = App.query("#modal").querySelectorAll("button");
    buttons.forEach((b) => (b.disabled = true));
    try {
      await work();
      App.state.busy = false;
      App.close();
      await App.loadPage({
        background: true,
      });
      return !App.state.error;
    } catch (e) {
      App.state.busy = false;
      buttons.forEach((b) => (b.disabled = false));
      if (e.code === "CASE_VERSION_CONFLICT") {
        App.modal(
          "최신 결과가 바뀌었습니다",
          /* HTML */ `<p class="description">
            이전 버전의 결정은 저장하지 않았습니다. 최신 버전
            v${App.esc(e.details.latest_version)}를 확인하세요.
          </p>`,
          '<button class="primary" data-action="latest">최신 결과 다시 보기</button>',
        );
      } else if (App.query("#modal").open) {
        App.query("#form-error").textContent = e.message + (e.traceId ? " · " + e.traceId : "");
      } else {
        App.state.error = e;
        App.render();
      }
      return false;
    }
  };

  App.currentContext = function currentContext() {
    const c = App.state.detail;
    return {
      runId: c.run_id,
      caseId: c.case_id,
      version: c.case_version,
    };
  };

  App.action = async function action(name) {
    if (name === "close") {
      App.close();
      return;
    }
    if (name === "reload") {
      await App.loadPage();
      return;
    }
    if (name === "folder") {
      if (!App.state.busy) App.query("#folder-input").click();
      return;
    }
    if (name === "pick-initial" || name === "pick-more") {
      if (!App.state.busy) App.query("#initial-file-input").click();
      return;
    }
    if (name === "register-files") {
      await App.registerFiles();
      return;
    }
    if (name === "finish-upload") {
      App.close();
      return;
    }
    if (name === "manifest") {
      App.state.manifest = null;
      await App.mutation(async () => {
        App.state.manifest = await App.api.createManifest(
          App.state.datasetId,
          App.state.dataset.closing_date,
        );
      });
      if (!App.state.manifest) return;
      App.modal(
        "실행 Manifest 확인",
        /* HTML */ `<p class="description">이 실행의 입력 스냅샷을 확인합니다.</p>
          <dl class="kv">
            <dt>Manifest</dt>
            <dd>${App.esc(App.state.manifest.manifest_id)}</dd>
            <dt>결산일</dt>
            <dd>${App.date(App.state.manifest.closing_date)}</dd>
            <dt>자료</dt>
            <dd>${App.state.manifest.files.length}개</dd>
            <dt>규칙 버전</dt>
            <dd>${App.esc(App.state.manifest.rule_version)}</dd>
            <dt>모델</dt>
            <dd>${App.esc(App.state.manifest.model)}</dd>
          </dl> `,
        '<button class="primary" data-action="start">실행 시작</button>',
        {
          manifestId: App.state.manifest.manifest_id,
        },
      );
      return;
    }
    if (name === "start") {
      const ctx = App.ui.modalContext;
      if (!ctx) return;
      await App.mutation(async () => {
        App.state.run = await App.api.startRun(ctx.manifestId, ctx.key);
        App.state.runId = App.state.run.run_id;
        App.state.casePage = 1;
        App.state.filter = "Todo";
        App.state.search = "";
      });
      if (App.state.run?.status === "Running") location.hash = App.link("run", null, null);
      return;
    }
    if (name === "retry-run") {
      await App.mutation(async () => {
        App.state.run = await App.api.retryRun(App.state.runId, App.api.newKey());
      });
      return;
    }
    if (name === "delete-projects") {
      // 되돌릴 수 없는 삭제라 확인 창에서 고른 프로젝트 이름을 보여 주고 한 번 더 묻는다
      const ids = [...App.ui.selectedProjects],
        names = App.state.projects.filter((p) => ids.includes(p.dataset_id)).map((p) => p.client_name);
      if (!ids.length) return;
      App.modal(
        "프로젝트 삭제",
        /* HTML */ `<p class="description">${names.map(App.esc).join(", ")}</p>
          <div class="notice error">
            선택한 프로젝트 ${ids.length}개의 업로드 자료·검토 결과·회계사 결정·추가자료 요청을 모두
            지웁니다. 지운 뒤에는 되돌릴 수 없습니다. 나중에 다시 볼 수도 있다면 보관함으로 옮기세요.
          </div>`,
        '<button class="danger" data-action="confirm-delete-projects">삭제하기</button>',
        { ids },
      );
      return;
    }
    if (name === "confirm-delete-projects") {
      const { ids } = App.ui.modalContext;
      await App.mutation(async () => {
        for (const id of ids) await App.api.deleteDataset(id);
        App.state.projects = App.state.projects.filter((p) => !ids.includes(p.dataset_id));
        App.ui.selectedProjects.clear();
        App.toast(`${ids.length > 1 ? `${ids.length}개 프로젝트를 ` : ""}삭제했습니다.`);
      });
      return;
    }
    if (name === "approve") {
      if (!App.has("Approve")) return;
      const { amount } = App.reviewerValues(App.state.detail);
      App.modal(
        "검토 완료",
        /* HTML */ `<p class="description">${App.esc(App.state.detail.customer_name)}</p>
          <div class="notice info">
            지금의 회계사 메모와 조정
            금액(${amount === null ? "미산정" : `${App.money(amount)}원`})으로 확정합니다. 완료한
            뒤에는 고칠 수 없습니다.
          </div>`,
        '<button class="primary" data-action="save-approval">검토 완료</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "save-approval") {
      const ctx = App.ui.modalContext;
      await App.mutation(async () => {
        await App.saveReview();
        await App.api.decide(
          ctx.runId,
          ctx.caseId,
          {
            expected_case_version: ctx.version,
            decision: "Approved",
            memo: App.reviewerValues(App.state.detail).memo,
          },
          ctx.key,
        );
        delete App.ui.reviewDraft?.[ctx.caseId];
        // 마지막 Case였으면 마감할 때가 됐다고 알린다
        const left = await Promise.all(
          ["Todo", "Waiting"].map((stage) => App.api.listCases(ctx.runId, { stage, page_size: 1 })),
        );
        App.toast(
          left.some((x) => x.total)
            ? "검토를 완료했습니다."
            : "모든 Case를 검토했습니다. 오른쪽 위 검토 마감으로 끝낼 수 있습니다.",
        );
      });
      return;
    }
    if (name === "close-review") {
      const t = App.reviewTotals();
      App.modal(
        "검토 마감",
        /* HTML */ `<p class="description">
            마감하면 결과를 저장하고 모든 Case가 읽기 전용이 됩니다. 되돌릴 수 없습니다.
          </p>
          <dl class="summary-rows">
            <div>
              <dt>검토한 Case</dt>
              <dd>${t.decided}건</dd>
            </div>
            <div>
              <dt>확정 조정</dt>
              <dd>
                ${App.eok(t.confirmed)}억 원 <small>AI 조정 후보 ${App.eok(t.proposed)}억 원</small>
              </dd>
            </div>
            <div>
              <dt>자료를 받지 못한 요청</dt>
              <dd>${t.sent}건</dd>
            </div>
          </dl>`,
        '<button class="primary" data-action="confirm-close-review">검토 마감</button>',
        { runId: App.state.runId },
      );
      return;
    }
    if (name === "confirm-close-review") {
      const ctx = App.ui.modalContext;
      await App.mutation(async () => {
        await App.api.closeRun(ctx.runId);
        App.toast("검토를 마감했습니다. 결과를 저장합니다.");
      });
      return;
    }
    if (name === "received") {
      const c = App.state.detail;
      await App.mutation(async () => {
        await App.api.markReceived(App.state.runId, c.case_id);
        App.toast("자료를 받아 미결로 옮겼습니다.");
      });
      return;
    }
    if (name === "latest") {
      App.close();
      await App.loadPage();
      return;
    }
    if (name === "request") {
      if (!App.has("CreateRequest")) return;
      const c = App.state.detail;
      App.modal(
        "추가자료 요청",
        /* HTML */ `<p class="description">${App.esc(c.customer_name)}</p>
          <label for="request-items">필요 자료</label
          ><textarea id="request-items">${App.esc(c.missing_items.join("\n"))}</textarea
          ><label for="request-reason">요청 사유</label
          ><textarea id="request-reason">${App.esc(c.action)}에 필요한 근거 확인</textarea>`,
        '<button data-action="copy-request">요청서 복사</button><button class="primary" data-action="send-request">요청</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "copy-request" || name === "send-request") {
      const ctx = App.ui.modalContext,
        items = App.query("#request-items")
          .value.split("\n")
          .map((x) => x.trim())
          .filter(Boolean),
        reason = App.query("#request-reason").value.trim();
      if (!items.length || !reason) {
        App.query("#form-error").textContent = "필요 자료와 요청 사유를 입력하세요.";
        return;
      }
      if (name === "copy-request") {
        await App.copyRequest(App.state.detail.customer_name, items, reason);
        return;
      }
      await App.mutation(async () => {
        const saved =
          ctx.saved ||
          (await App.api.createRequest({
            run_id: ctx.runId,
            case_id: ctx.caseId,
            expected_case_version: ctx.version,
            required_items: items,
            reason,
          }));
        ctx.saved = saved;
        await App.api.recordSent(saved.request_id, { sent_at: new Date().toISOString(), note: "" });
        App.toast("요청했습니다. 자료 대기로 옮겼고, 자료를 받으면 '자료 받음'을 누르세요.");
      });
      return;
    }
    if (name === "received-request") {
      const r = App.state.requests.find((x) => x.request_id === App.ui.receivedRequest);
      if (!r) return;
      await App.mutation(async () => {
        await App.api.markReceived(r.run_id, r.case_id);
        App.toast("자료를 받아 미결로 옮겼습니다.");
      });
      return;
    }
    if (name === "export") {
      App.modal(
        "검토 결과 내보내기",
        '<p class="description">검증된 결과·Pending·실패·요청 정보를 다운로드합니다.</p><label for="export-format">파일 형식</label><select id="export-format"><option value="json">JSON</option><option value="csv">CSV</option></select>',
        '<button class="primary" data-action="download">↓ 다운로드</button>',
        {
          runId: App.endpointRun(),
        },
      );
      return;
    }
    if (name === "download") {
      const format = App.query("#export-format").value,
        ctx = App.ui.modalContext;
      await App.mutation(async () => {
        const blob = await App.api.exportRun(ctx.runId, format),
          url = URL.createObjectURL(blob),
          a = document.createElement("a");
        a.href = url;
        a.download = `결산검토_${ctx.runId}.${format}`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        App.toast("결과 파일을 다운로드했습니다.");
      });
      return;
    }
    if (name === "save-sent") {
      const ctx = App.ui.modalContext,
        sent = App.query("#sent-at").value;
      if (!sent) {
        App.query("#form-error").textContent = "발송 시각을 입력하세요.";
        return;
      }
      await App.mutation(async () => {
        await App.api.recordSent(ctx.requestId, {
          sent_at: new Date(sent).toISOString(),
          note: App.query("#sent-note").value,
        });
        App.toast("외부 발송 사실을 기록했습니다.");
      });
    }
  };

  // 보관함 ↔ 업무함. 되돌릴 수 있는 이동이라 확인 창 없이 바로 옮긴다
  App.moveProjects = async function moveProjects(ids, archived) {
    if (App.state.busy || !ids.length) return;
    App.state.busy = true;
    try {
      for (const id of ids) {
        const saved = await App.api.setArchived(id, archived);
        const p = App.state.projects.find((x) => x.dataset_id === id);
        if (p) p.archived = saved.archived;
        if (App.state.dataset?.dataset_id === id) App.state.dataset = saved;
      }
      App.ui.selectedProjects.clear();
      const count = ids.length > 1 ? `${ids.length}개 프로젝트를 ` : "";
      App.toast(archived ? `${count}보관함으로 옮겼습니다.` : `${count}업무함으로 꺼냈습니다.`);
    } catch (e) {
      App.state.error = e;
    } finally {
      App.state.busy = false;
      App.render();
    }
  };

  // 요청서 글: 거래처에 그대로 보낼 수 있게
  App.requestText = (customer, items, reason) =>
    `추가자료 요청\n대상: ${customer || "-"}\n필요 자료:\n${items.map((x) => `- ${x}`).join("\n")}\n사유: ${reason}`;
  App.copyRequest = async function copyRequest(customer, items, reason) {
    const text = App.requestText(customer, items, reason);
    try {
      await navigator.clipboard.writeText(text);
      App.toast("요청서를 복사했습니다.");
    } catch {
      App.modal("요청서 복사", /* HTML */ `<textarea id="copy-text">${App.esc(text)}</textarea>`);
      App.query("#copy-text").select();
    }
  };

  // 회계사 의견·조정 금액 저장 (고친 것이 있을 때만). 화면 전체를 다시 그리지 않는다 (입력 중 커서 유지)
  App.saveReview = async function saveReview() {
    const c = App.state.detail;
    if (!c || c.stage === "Done") return;
    const { memo, amount } = App.reviewerValues(c);
    if (memo === c.reviewer_memo && amount === c.reviewer_adjustment_krw) return;
    const saved = await App.api.saveReview(c.run_id, c.case_id, {
      memo,
      adjustment_amount_krw: amount,
    });
    Object.assign(c, {
      reviewer_memo: saved.reviewer_memo,
      reviewer_adjustment_krw: saved.reviewer_adjustment_krw,
    });
    const state = App.query("#review-save-state");
    if (state) state.textContent = "임시 저장했습니다.";
  };

  // 색 플래그: 바로 표에 반영하고 저장한다. 실패하면 되돌린다
  App.setFlag = async function setFlag(caseId, flag) {
    const c = App.state.cases.find((x) => x.case_id === caseId);
    const before = c?.flag ?? null;
    App.ui.flagMenu = null;
    if (c) c.flag = flag;
    App.render();
    try {
      await App.api.setFlag(App.state.runId, caseId, flag);
    } catch (e) {
      if (c) c.flag = before;
      App.state.error = e;
      App.render();
    }
  };

  App.showCase = async function showCase(id, runId = App.state.runId) {
    App.ui.detailTab = "calc";
    App.ui.caseLedgerPage = 1;
    App.state.selectedDoc = 0;
    App.state.previewPage = 1;
    App.state.detail = null;
    const hash = App.link("case", id, runId === App.latestRunId() ? null : runId);
    if (location.hash === hash) await App.loadPage();
    else location.hash = hash;
  };
})();
