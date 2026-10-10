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

  App.track = function track(j) {
    App.state.job = j;
    App.state.jobs = App.state.jobs.filter((x) => x.job_id !== j.job_id);
    App.state.jobs.push({
      job_id: j.job_id,
      run_id: j.run_id,
      case_id: j.case_id,
    });
    App.remember();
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
      location.hash = "upload";
      return;
    }
    if (name === "view-completed-cases") {
      if (App.state.run?.status !== "Completed" || App.state.run.run_id !== App.ui.uploadRunId)
        return;
      App.state.runId = App.ui.uploadRunId;
      App.ui.uploadRunId = null;
      App.remember();
      location.hash = "cases";
      return;
    }
    if (name === "sample") {
      App.state.datasetId = "dataset-example-001";
      App.state.runId = null;
      App.ui.uploadRunId = null;
      App.state.jobs = [];
      App.remember();
      await App.mutation(async () => {
        App.state.dataset = await App.api.getDataset(App.state.datasetId);
        await App.createUploadedRun();
      });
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
          </dl>
          ${App.config.mode === "mock"
            ? '<p class="source">목업 모드 · 문서/AI 분석은 시나리오로 재현합니다.</p>'
            : ""}`,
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
        App.state.filter = "";
        App.state.search = "";
        App.state.version = null;
        App.remember();
      });
      if (App.state.run?.status === "Running") {
        App.ui.uploadRunId = App.state.runId;
        App.remember();
        location.hash = "upload";
      }
      return;
    }
    if (name === "retry-run") {
      await App.mutation(async () => {
        App.state.run = await App.api.retryRun(App.state.runId, App.api.newKey());
      });
      return;
    }
    if (name === "simulate-run-failure") {
      window.ATECH_MOCK_API.simulateRunFailure(App.state.runId);
      await App.loadPage();
      return;
    }
    if (name === "simulate-job-failure") {
      window.ATECH_MOCK_API.simulateJobFailure(App.state.job.job_id);
      App.toast("재평가 실패 상황을 설정했습니다.");
      return;
    }
    if (name === "approve") {
      if (!App.has("Approve")) return;
      App.modal(
        "검토의견 승인",
        /* HTML */ `<p class="description">
            ${App.esc(App.state.detail.customer_name)} · v${App.state.detail.case_version}
          </p>
          <div class="notice info">
            현재 버전의 의견을 승인합니다. 업무 Status는 유지되며 전표는 반영되지 않습니다.
          </div>
          <label for="decision-memo">승인 메모 (선택)</label
          ><textarea id="decision-memo"></textarea>`,
        '<button class="primary" data-action="save-approval">승인 저장</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "save-approval") {
      const ctx = App.ui.modalContext,
        memo = App.query("#decision-memo").value;
      await App.mutation(async () => {
        await App.api.decide(
          ctx.runId,
          ctx.caseId,
          {
            expected_case_version: ctx.version,
            decision: "Approved",
            memo,
            return_stage: null,
          },
          ctx.key,
        );
        App.toast("검토의견 승인을 저장했습니다.");
      });
      return;
    }
    if (name === "reject") {
      if (!App.has("Reject")) return;
      App.modal(
        "반려 후 재실행",
        /* HTML */ `<p class="description">
            ${App.esc(App.state.detail.customer_name)} · v${App.state.detail.case_version}
          </p>
          <label for="return-stage">복귀 단계</label
          ><select id="return-stage">
            <option>Evidence</option>
            <option>Calculation</option>
            <option>Accounting</option></select
          ><label for="reject-reason">반려 사유 (필수)</label
          ><textarea id="reject-reason"></textarea>`,
        '<button class="primary" data-action="save-rejection">반려 후 재실행</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "save-rejection") {
      const memo = App.query("#reject-reason").value.trim(),
        stage = App.query("#return-stage").value,
        ctx = App.ui.modalContext;
      if (!memo) {
        App.query("#form-error").textContent = "반려 사유를 입력하세요.";
        return;
      }
      await App.mutation(async () => {
        App.track(
          await App.api.decide(
            ctx.runId,
            ctx.caseId,
            {
              expected_case_version: ctx.version,
              decision: "Rejected",
              memo,
              return_stage: stage,
            },
            ctx.key,
          ),
        );
        App.state.version = null;
        App.toast("반려를 접수하고 재평가를 시작했습니다.");
      });
      return;
    }
    if (name === "latest") {
      App.state.version = null;
      App.close();
      await App.loadPage();
      return;
    }
    if (name === "request") {
      if (!App.has("CreateRequest")) return;
      App.modal(
        "추가자료 요청 초안",
        /* HTML */ `<p class="description">
            ${App.esc(App.state.detail.customer_name)} · v${App.state.detail.case_version}
          </p>
          <label for="request-items">필요 자료 · 줄바꿈으로 구분</label
          ><textarea id="request-items">
${App.esc(App.state.detail.missing_items.join("\n"))}</textarea
          ><label for="request-reason">요청 사유</label
          ><textarea id="request-reason">
${App.esc(App.state.detail.action)}에 필요한 근거 확인</textarea
          >
          <p class="source">초안만 저장합니다. 실제 발송은 하지 않습니다.</p>`,
        '<button class="primary" data-action="save-request">초안 저장</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "save-request") {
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
      await App.mutation(async () => {
        await App.api.createRequest({
          run_id: ctx.runId,
          case_id: ctx.caseId,
          expected_case_version: ctx.version,
          required_items: items,
          reason,
        });
        App.toast("추가자료 요청 초안을 저장했습니다.");
      });
      return;
    }
    if (name === "upload") {
      if (!App.has("AddEvidence")) return;
      App.state.files = [];
      App.modal(
        "자료 추가 후 재평가",
        /* HTML */ `<p class="description">
            ${App.esc(App.state.detail.customer_name)} · v${App.state.detail.case_version}
          </p>
          <div class="upload-zone" id="upload-zone" tabindex="0" role="button">
            <strong>PDF · Excel 파일 선택 또는 드래그</strong>
            <p>등록 후 서버의 재평가 완료를 확인합니다.</p>
            <button data-action="pick-evidence">파일 선택</button>
          </div>
          <div id="staged-files" class="file-list"></div>
          ${App.config.mode === "mock"
            ? '<div class="notice info">목업은 파일 내용을 분석하지 않아 기존 판정을 유지합니다.</div>'
            : ""}`,
        '<button class="primary" data-action="save-upload">등록 후 재평가</button>',
        App.currentContext(),
      );
      return;
    }
    if (name === "pick-evidence") {
      App.query("#evidence-input").click();
      return;
    }
    if (name === "save-upload") {
      const ctx = App.ui.modalContext;
      if (!App.state.files.length) {
        App.query("#form-error").textContent = "PDF 또는 Excel 파일을 선택하세요.";
        return;
      }
      await App.mutation(async () => {
        const uploaded =
          ctx.uploaded || (await App.api.uploadFiles(App.state.datasetId, App.state.files));
        ctx.uploaded = uploaded;
        if (!uploaded.accepted.length)
          throw new App.api.ApiError(400, {
            error: {
              message: uploaded.errors[0]?.message || "등록할 수 있는 파일이 없습니다.",
            },
          });
        if (uploaded.errors.length || uploaded.excluded.length)
          App.toast(
            `접수 ${uploaded.accepted.length}개 · 제외/실패 ${uploaded.errors.length + uploaded.excluded.length}개`,
          );
        App.track(
          await App.api.reevaluate(
            ctx.runId,
            ctx.caseId,
            {
              expected_case_version: ctx.version,
              added_file_ids: uploaded.accepted.map((f) => f.file_id),
            },
            ctx.key,
          ),
        );
        App.state.version = null;
        App.toast("자료를 등록하고 재평가를 시작했습니다.");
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
    if (name === "reset") {
      App.modal(
        "목업 데이터 초기화",
        '<p class="description">목업 실행·결정·요청 이력을 초기화합니다.</p>',
        '<button class="danger" data-action="confirm-reset">초기화</button>',
      );
      return;
    }
    if (name === "confirm-reset") {
      App.stopPoll();
      window.ATECH_MOCK_API.reset();
      App.ui.uploadRunId = null;
      App.ui.dashboardRun = null;
      App.state.runId = null;
      App.state.datasetId = App.config.datasetId;
      App.state.jobs = [];
      App.state.job = null;
      App.state.version = null;
      App.state.filter = "";
      App.state.search = "";
      App.remember();
      App.close();
      location.hash = "upload";
      await App.loadPage();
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

  App.showCase = async function showCase(id, runId = App.state.runId) {
    App.ui.detailTab = "overview";
    App.state.runId = runId;
    App.state.version = null;
    App.state.selectedDoc = 0;
    App.state.previewPage = 1;
    App.state.detail = null;
    App.state.latest = null;
    App.state.job = null;
    App.remember();
    const hash = "case/" + encodeURIComponent(id);
    if (location.hash.slice(1) === hash) await App.loadPage();
    else location.hash = hash;
  };
})();
