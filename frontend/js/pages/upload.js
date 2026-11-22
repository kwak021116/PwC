// Shared application module: pages/upload.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.pendingUploadFiles = function pendingUploadFiles() {
    return (
      App.state.dataset?.pending_files ||
      (App.state.run?.status === "Completed" ? [] : App.state.dataset?.files || [])
    );
  };
  App.registrationPanel = function registrationPanel({ newProject = false } = {}) {
    const count = App.pendingUploadFiles().length;
    return /* HTML */ `<section class="panel registration-panel">
      <div
        id="initial-upload-zone"
        class="upload-zone"
        tabindex="0"
        role="button"
        aria-label="결산자료 파일 선택"
      >
        <div class="upload-empty">
          <span class="upload-symbol">↑</span><strong>파일을 여기에 놓거나 선택하세요</strong>
          <p>PDF · Excel(.xlsx) / 여러 파일 또는 폴더 등록</p>
          <div class="actions">
            <button class="primary" data-action="pick-initial">파일 선택</button
            ><button data-action="folder">자료 폴더 선택</button>
          </div>
        </div>
        ${newProject
          ? /* HTML */ `<div class="staged-box">
              <div class="panel-heading">
                <h2>
                  선택한 자료
                  <span class="muted" id="staged-total" style="font-size:13px"></span>
                </h2>
                <div class="staged-actions">
                  <button class="link-button" data-action="pick-initial">파일 추가</button
                  ><button class="link-button" data-action="folder">폴더 추가</button
                  ><button class="link-button muted-link" data-action="clear-staged">
                    모두 제거
                  </button>
                </div>
              </div>
              <div id="staged-files" class="file-list staged-scroll"></div>
            </div>`
          : ""}
      </div>
      ${newProject
        ? /* HTML */ `<div class="actions" style="margin-top:18px; justify-content:flex-end">
            <button class="primary" data-action="register-files">등록하고 검토 시작</button>
          </div>`
        : /* HTML */ `<div class="input-status">
            <span
              >${count
                ? `등록 자료 ${count}개 · 등록 후 검토를 자동 시작합니다.`
                : "아직 등록된 자료가 없습니다."}</span
            >${count
              ? /* HTML */ `<button
                  class="primary"
                  data-action="manifest"
                  ${App.state.busy || App.activeRun() ? "disabled" : ""}
                >
                  ${App.activeRun() ? "검토 진행 중" : "검토 시작"}
                </button>`
              : ""}
          </div>`}
    </section>`;
  };

  App.registeredFiles = function registeredFiles() {
    const files = App.pendingUploadFiles();
    return /* HTML */ `<section class="panel">
      <div class="panel-heading">
        <h2>등록 자료 ${files.length}개</h2>
        <a href="${App.link("documents")}" class="original-link">자료 확인 →</a>
      </div>
      <div class="registered-files">
        ${files
          .map(
            (f) =>
              /* HTML */ `<div>
                <span>${App.esc(f.kind)}</span><strong>${App.esc(f.name)}</strong
                ><small
                  >${f.parse_status === "Queued"
                    ? "접수됨 · 분석 대기"
                    : App.esc(f.parse_status)}</small
                >
              </div>`,
          )
          .join("")}
      </div>
    </section>`;
  };

  App.initialUpload = function initialUpload(files) {
    if (App.state.busy) return;
    if (App.route().name === "new") {
      // 새 프로젝트 화면은 고른 자료를 화면 안 목록에 모은다
      App.state.files.push(...files);
      App.renderStaged();
      return;
    }
    App.state.files = [...files];
    if (!App.state.files.length) return;
    App.modal(
      "결산자료 등록",
      /* HTML */ `<p class="description">
          선택한 자료를 확인한 뒤 등록하세요. 지원하지 않는 형식과 제외 자료는 접수 결과에서
          안내합니다.
        </p>
        <div id="staged-files" class="file-list"></div>
        <button data-action="pick-more">파일 더 선택</button>`,
      '<button class="primary" data-action="register-files">자료 등록</button>',
      {
        initialUpload: true,
      },
    );
    App.renderStaged();
  };

  App.renderStaged = function renderStaged() {
    const container = App.query("#staged-files");
    if (!container) return;
    container.innerHTML =
      App.state.files
        .map(
          (f, i) =>
            /* HTML */ `<div class="staged-row">
              <span
                ><strong>${App.esc(f.name)}</strong
                ><small
                  >${App.esc(f.webkitRelativePath || f.name)} ·
                  ${App.fileSize(f.size)}${!/\.(pdf|xlsx)$/i.test(f.name)
                    ? " · 지원하지 않는 형식"
                    : ""}</small
                ></span
              ><button
                data-action="remove-staged"
                data-index="${i}"
                aria-label="${App.esc(f.name)} 선택 제거"
              >
                제거
              </button>
            </div>`,
        )
        .join("") || "<p>선택한 파일이 없습니다.</p>";
    App.query("#initial-upload-zone")?.classList.toggle("has-staged", App.state.files.length > 0);
    const total = App.query("#staged-total");
    if (total) total.textContent = `총 ${App.state.files.length}개`;
    const button = App.query('[data-action="register-files"]');
    if (button) button.disabled = !App.state.files.length || App.state.busy;
  };

  App.registerFiles = async function registerFiles() {
    if (App.state.busy || !App.state.files.length) return;
    const files = [...App.state.files],
      button = App.query('[data-action="register-files"]');
    if (button) button.textContent = "등록 중…";
    App.state.uploadReport = null;
    const creating = App.route().name === "new";
    if (creating) {
      const form = App.newProjectForm();
      if (!form.client_name || App.closingDateWarning(form.closing_date)) {
        App.query("#closing-warning").textContent = form.client_name
          ? App.closingDateWarning(form.closing_date)
          : "고객사명을 입력하세요.";
        if (button) button.textContent = "등록하고 검토 시작";
        return;
      }
    }
    // 등록 뒤 화면을 다시 불러오면 state.datasetId가 비워지므로 이동할 프로젝트를 여기서 잡아 둔다
    let projectId = App.state.datasetId;
    const success = await App.mutation(async () => {
      if (creating) {
        // 자료 등록이 실패해 다시 누르면 앞에서 만든 프로젝트를 그대로 쓴다
        if (!App.ui.newProjectId)
          App.ui.newProjectId = (await App.api.createDataset(App.newProjectForm())).dataset_id;
        App.state.datasetId = App.ui.newProjectId;
        projectId = App.ui.newProjectId;
      }
      App.state.uploadReport = await App.api.uploadFiles(App.state.datasetId, files);
      if (App.state.uploadReport.accepted.length) {
        App.state.dataset = await App.api.getDataset(App.state.datasetId);
        await App.createUploadedRun();
      }
    });
    if (!success || !App.state.uploadReport) {
      if (button) button.textContent = creating ? "등록하고 검토 시작" : "자료 등록";
      return;
    }
    const report = App.state.uploadReport;
    App.state.uploadReport = null;
    if (report.accepted.length) {
      App.ui.newProject = null;
      App.ui.newProjectId = null;
      location.hash = "#p/" + encodeURIComponent(projectId) + "/run";
      if (!report.excluded.length && !report.errors.length) {
        App.toast(`자료 ${report.accepted.length}개 접수 · 검토를 시작했습니다.`);
        return;
      }
    }
    App.modal(
      "자료 접수 결과",
      /* HTML */ `<p class="description">
          접수 ${report.accepted.length}개 · 제외 ${report.excluded.length}개 · 실패
          ${report.errors.length}개
        </p>
        <div class="modal-files">
          ${report.accepted
            .map((f) => /* HTML */ `<div>접수 · ${App.esc(f.name)}</div>`)
            .join("")}${report.excluded
            .map((f) => /* HTML */ `<div>제외 · ${App.esc(f.name)} · ${App.esc(f.reason)}</div>`)
            .join("")}${report.errors
            .map((f) => /* HTML */ `<div>실패 · ${App.esc(f.name)} · ${App.esc(f.message)}</div>`)
            .join("")}
        </div>
        <p class="source">
          ${report.accepted.length
            ? "자료 접수 후 검토를 시작했습니다. 검토 실행 화면에서 진행 상태를 확인하세요."
            : "접수된 파일이 없습니다. PDF 또는 XLSX 자료를 다시 선택하세요."}
        </p>`,
      '<button class="primary" data-action="finish-upload">확인</button>',
    );
  };

  App.createUploadedRun = async function createUploadedRun() {
    const manifest = await App.api.createManifest(
      App.state.datasetId,
      App.state.dataset.closing_date,
    );
    App.state.run = await App.api.startRun(manifest.manifest_id, App.api.newKey());
    App.state.runId = App.state.run.run_id;
    App.state.casePage = 1;
    App.state.filter = "";
    App.state.search = "";
  };

  // 화면에 보여 줄 단계와 이름. 인계·회계사 검토 대기·결과 저장은 내부 단계라 숨긴다.
  App.stepLabels = {
    normalize: "원장 정규화",
    match: "계약·증빙 매칭",
    review: "계약·증빙 검토",
    opinion: "검토 의견 생성",
  };

  // 진행바: 단계 4개를 같은 폭으로 나누고, 진행 중 단계 칸 안에서는 칸 끝의 90%까지
  // 1 − e^(−t/τ)로 점점 느리게 다가간다. τ(초)는 단계별 대략 걸리는 시간 (docs/web-연결.md)
  App.stepTau = { normalize: 3, match: 20, review: 40, opinion: 20 };
  App.progressTarget = function progressTarget(r) {
    const steps = (r.steps || []).filter((x) => x.key in App.stepLabels);
    if (!steps.length) return 0;
    if (r.status === "Completed") return 100;
    const completed = steps.filter((x) => ["Completed", "Skipped"].includes(x.status)).length,
      current = steps.find((x) => x.status === "Running");
    let part = 0;
    if (current && r.status !== "Failed") {
      if (App.ui.stepClockRun !== r.run_id) App.ui.stepClock = {}; // 다른 실행의 단계 시각은 버린다
      App.ui.stepClockRun = r.run_id;
      const clock = (App.ui.stepClock ||= {}),
        key = `${r.run_id}:${current.key}:${current.attempt || 1}`;
      clock[key] ||= Date.now(); // 이 단계가 진행 중인 것을 처음 본 때부터 잰다
      const t = (Date.now() - clock[key]) / 1000;
      part = 0.9 * (1 - Math.exp(-t / (App.stepTau[current.key] || 20)));
    }
    return ((completed + part) / steps.length) * 100;
  };
  // 매 프레임 보이는 값을 목표로 조금씩 당긴다 (줄지 않음). 단계가 끝나 목표가 뛰어도 부드럽게 따라붙는다
  App.progressShownFor = (r) =>
    App.ui.progressShown?.runId === r.run_id ? App.ui.progressShown.value : App.progressTarget(r);
  App.tickProgress = function tickProgress() {
    if (App.ui.progressLoop || typeof requestAnimationFrame !== "function") return;
    App.ui.progressLoop = true;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const frame = () => {
      const track = App.query(".workflow-panel .progress-track"),
        fill = track?.querySelector(".progress-fill"),
        r = App.state.run;
      if (!fill || !r) {
        App.ui.progressLoop = false;
        return;
      }
      const target = App.progressTarget(r),
        shown = App.progressShownFor(r),
        next = Math.max(shown, reduce ? target : shown + (target - shown) * 0.08);
      App.ui.progressShown = { runId: r.run_id, value: next };
      fill.style.width = `${next}%`;
      track.setAttribute("aria-valuenow", String(Math.round(next)));
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  };

  // 검토 실행 상태: 단계를 나열하지 않고 지금 하는 일 하나와 전체 진행바만 보인다
  App.progress = function progress() {
    const r = App.state.run,
      steps = (r.steps || []).filter((x) => x.key in App.stepLabels),
      current = steps.find((x) => ["Running", "Queued"].includes(x.status)),
      failed = r.status === "Failed",
      label = current ? App.stepLabels[current.key] : "";
    return /* HTML */ `<section class="panel workflow-panel">
      ${r.error
        ? /* HTML */ `<div class="notice error">
            <strong>${App.esc(r.error.message)}</strong>미검증 결과는 확정하지 않습니다.
          </div>`
        : ""}
      <div
        class="progress-track"
        data-run-id="${App.esc(r.run_id)}"
        role="progressbar"
        aria-label="검토 진행률"
        aria-valuemin="0"
        aria-valuemax="100"
        aria-valuenow="${Math.round(App.progressShownFor(r))}"
      >
        <div class="progress-fill" style="width:${App.progressShownFor(r)}%"></div>
      </div>
      <div class="run-now" role="status">
        ${failed ? "" : App.spinner("loading-spinner")}
        <strong
          >${failed
            ? label
              ? `${App.esc(label)} 단계에서 중단되었습니다.`
              : "검토가 중단되었습니다."
            : label
              ? `${App.esc(label)} 중입니다.`
              : "검토를 준비하고 있습니다."}</strong
        >
      </div>
      ${r.retryable
        ? '<div class="actions"><button class="primary" data-action="retry-run">실패 단계부터 재시도</button></div>'
        : failed && App.pendingUploadFiles().length
          ? '<div class="actions"><button class="primary" data-action="manifest">검토 다시 시작</button></div>'
          : ""}
    </section>`;
  };

  App.stageFiles = function stageFiles(files) {
    App.state.files = [...files].filter((f) => /\.(pdf|xlsx)$/i.test(f.name));
    App.query("#staged-files").textContent = App.state.files.map((f) => f.name).join(" · ");
    App.query("#form-error").textContent = App.state.files.length
      ? ""
      : "PDF 또는 Excel 파일만 등록하세요.";
  };

  App.newProjectForm = function newProjectForm() {
    return {
      client_name: (App.query("#project-client")?.value || "").trim(),
      closing_date: App.query("#project-closing")?.value || "",
    };
  };
})();
