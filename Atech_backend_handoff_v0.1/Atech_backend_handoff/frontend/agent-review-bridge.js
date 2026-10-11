(() => {
  const API_URL = '/api/v1/agent-reviews';
  const MAX_BYTES = 4 * 1024 * 1024;
  let latestResult = null;
  let busy = false;
  let message = '';
  let error = false;
  let pendingIdempotency = null;
  let fullRunBusy = false;
  let fullRunSource = 'run';
  let fullRunState = null;
  let fullRunError = '';
  let fullRunTimer = null;

  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[c]);
  const stageLabel = stage => ({
    queued: '대기 중', stages_1_2_complete: '1·2단계 완료', stage_3: '3단계 Evidence Review',
    stages_1_4: '1·2단계 원장 정규화·후보 선별', stage_4: '4단계 Code 계산', handoff_ready: 'Agent03·04 입력 준비',
    agents_5_6: '5·6단계 검토', completed: '전체 완료', failed: '실행 중단'
  })[stage] || stage;
  function runCounts(run) {
    const results = run?.results || [];
    const failed = results.filter(item => item.status === 'Failed').length;
    return { processed: Number(run?.completed_cases || 0), failed, succeeded: results.length - failed };
  }
  function runStatusLabel(run) {
    if (run?.status === 'Completed') return '전체 실행 성공';
    if (run?.status === 'CompletedWithFailures') return '실행은 끝났지만 Case 실패가 있습니다';
    if (run?.status === 'Failed') return '전체 실행 실패';
    return stageLabel(run?.stage || 'queued');
  }
  function pipelineProgress(run) {
    const stage = run?.stage || 'queued';
    const steps = [
      { label: '자료 정규화', state: 'queued' },
      { label: '후보 선별', state: 'queued' },
      { label: '증빙 검토', state: 'queued' },
      { label: '코드 계산', state: 'queued' },
      { label: '회계 의견 초안', state: 'queued' },
      { label: '독립 검토', state: 'queued' },
    ];
    let percent = 0;
    if (stage === 'stages_1_4') {
      steps[0].state = steps[1].state = 'active';
    } else if (stage === 'stages_1_2_complete') {
      steps[0].state = steps[1].state = 'complete';
      steps[2].state = 'active';
      percent = 33;
    } else if (stage === 'stage_3') {
      steps[0].state = steps[1].state = 'complete';
      steps[2].state = 'active';
      percent = 33;
    } else if (stage === 'stage_4') {
      steps.slice(0, 3).forEach(step => { step.state = 'complete'; });
      steps[3].state = 'active';
      percent = 50;
    } else if (stage === 'handoff_ready') {
      steps.slice(0, 4).forEach(step => { step.state = 'complete'; });
      steps[4].state = steps[5].state = 'active';
      percent = 67;
    } else if (stage === 'agents_5_6') {
      steps.slice(0, 4).forEach(step => { step.state = 'complete'; });
      steps[4].state = steps[5].state = 'active';
      const total = Number(run?.total_cases || 0);
      const completed = Number(run?.completed_cases || 0);
      percent = 67 + (total ? Math.min(1, completed / total) * 33 : 0);
    } else if (stage === 'completed') {
      steps.forEach(step => { step.state = 'complete'; });
      percent = 100;
    } else if (stage === 'failed') {
      // The API currently reports a generic failed stage, not the last successful step.
      // Keep the stage nodes neutral rather than guessing where the failure occurred.
      percent = null;
    }
    return { steps, percent: percent == null ? null : Math.round(percent) };
  }
  function pipelineStepper(run) {
    const view = pipelineProgress(run);
    const completed = view.steps.filter(step => step.state === 'complete').length;
    const percentText = view.percent == null ? '마지막 중단 단계는 실행 로그에서 확인' : `${view.percent}% · ${completed}/6단계 완료`;
    const caseText = run?.stage === 'agents_5_6' && run?.total_cases
      ? `<p class="pipeline-case-progress">Case 처리 ${escapeHtml(run.completed_cases || 0)} / ${escapeHtml(run.total_cases)}건${run.current_case ? ` · 현재 ${escapeHtml(run.current_case)}` : ''}</p>`
      : '';
    return `<div class="pipeline-progress-visual">
      <div class="pipeline-progress-heading"><strong>단계 진행</strong><span>${percentText}</span></div>
      ${view.percent == null ? '<div class="pipeline-progress-track failed" role="progressbar" aria-label="전체 파이프라인 실행 중단"></div>' : `<div class="pipeline-progress-track" role="progressbar" aria-label="단계 기반 파이프라인 진행도" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${view.percent}"><span style="width:${view.percent}%"></span></div>`}
      <ol class="pipeline-steps">${view.steps.map((step, index) => `<li class="pipeline-step ${step.state}"><span class="pipeline-step-number">${step.state === 'complete' ? '✓' : String(index + 1).padStart(2, '0')}</span><span class="pipeline-step-label">${step.label}</span><span class="pipeline-step-state">${step.state === 'complete' ? '완료' : step.state === 'active' ? '진행 중' : '대기'}</span></li>`).join('')}</ol>
      <p class="pipeline-progress-note">단계 기준 진행도이며 예상 시간 비율은 아닙니다. 5·6단계는 Case별 Agent 3·4 처리가 함께 진행됩니다.</p>${caseText}
    </div>`;
  }
  function caseErrorText(item) {
    if (item?.error_message) return item.error_message;
    if (item?.error === 'RateLimitError') return 'LLM API 사용 한도 또는 크레딧 문제. API 제공자 사용량·결제 상태를 확인하세요.';
    if (item?.error === 'ValueError') return 'Agent 결과 형식 또는 입력 검증 실패. 실행 폴더의 상세 로그를 확인하세요.';
    return item?.error || '—';
  }
  function renderCaseDetail(item) {
    const errorContent = item?.error
      ? `<div class="detail-error-summary"><strong>${escapeHtml(item.error)} · ${escapeHtml(caseErrorText(item))}</strong>${item.error_detail
        ? `<h3>기술 상세</h3><pre>${escapeHtml(item.error_detail)}</pre>`
        : '<p class="detail-empty">이 실행 기록에는 상세 예외 메시지가 없습니다. 새 실행부터 상세 원인이 기록됩니다.</p>'}</div>`
      : '';
    const evidenceReferences = Array.isArray(item?.evidence_references) ? item.evidence_references : [];
    const calculations = Array.isArray(item?.calculations) ? item.calculations : [];
    const basisReferences = Array.isArray(item?.basis_references) ? item.basis_references : [];
    const evidenceById = new Map(evidenceReferences.map(reference => [reference.reference_id, reference]));
    const calculationById = new Map(calculations.map(calculation => [calculation.calculation_id, calculation]));
    const basisContent = basisReferences.length
      ? `<h3>LLM이 연결한 근거</h3><ul class="detail-basis-list">${basisReferences.map(basis => {
        if (basis.reference_type === 'Calculation') {
          const calculation = calculationById.get(basis.reference_id);
          return `<li><strong>${escapeHtml(calculation?.name || '계산 근거')} · ${escapeHtml(basis.reference_id)}</strong><br><span>${escapeHtml(basis.supports || '')}</span>${calculation ? `<small>${escapeHtml(calculation.formula || calculation.explanation || '')}${calculation.result != null ? ` · 결과 ${escapeHtml(calculation.result)} ${escapeHtml(calculation.result_unit || '')}` : ''}</small>` : ''}</li>`;
        }
        const reference = evidenceById.get(basis.reference_id);
        const location = reference ? [reference.page_number ? `${reference.page_number}쪽` : '', reference.sheet ? `${reference.sheet}${reference.row ? ` ${reference.row}행` : ''}` : '', reference.section || ''].filter(Boolean).join(' · ') : '';
        return `<li><strong>${escapeHtml(reference?.filename || '문서 근거')} · ${escapeHtml(basis.reference_id)}${location ? ` · ${escapeHtml(location)}` : ''}</strong><br><span>${escapeHtml(basis.supports || '')}</span>${reference?.quote ? `<blockquote>${escapeHtml(reference.quote)}</blockquote>` : ''}</li>`;
      }).join('')}</ul>`
      : `<p class="detail-empty">${item?.evidence === 'Insufficient' ? '자료 부족으로 연결할 수 있는 확정 근거가 없습니다.' : 'LLM 의견에 연결된 근거가 결과에 기록되지 않았습니다.'}</p>`;
    const screeningFindings = Array.isArray(item?.screening_findings) ? item.screening_findings : [];
    const screeningContent = item?.selection_reason || screeningFindings.length
      ? `<h3>검토 대상으로 선정된 이유</h3>${item?.selection_reason ? `<p>${escapeHtml(item.selection_reason)}</p>` : ''}${screeningFindings.length ? `<ul>${screeningFindings.map(finding => `<li><strong>${escapeHtml(finding.technique || '분석 신호')}</strong> · ${escapeHtml(finding.description || '')}${finding.metrics ? `<small>${escapeHtml(JSON.stringify(finding.metrics))}</small>` : ''}</li>`).join('')}</ul>` : ''}`
      : '';
    const requirements = Array.isArray(item?.evidence_requirements) ? item.evidence_requirements : [];
    const requirementContent = requirements.length
      ? `<h3>필수 증빙 확인</h3><ul>${requirements.map(requirement => `<li><strong>${escapeHtml(requirement.key)} · ${requirement.satisfied ? '충족' : '미충족'}</strong>${requirement.missing_item ? ` · ${escapeHtml(requirement.missing_item)}` : ''}${requirement.evidence_reference_ids?.length ? `<small>연결 근거: ${escapeHtml(requirement.evidence_reference_ids.join(', '))}</small>` : ''}</li>`).join('')}</ul>`
      : '';
    const evidenceContent = evidenceReferences.length
      ? `<h3>Stage 3에서 확인한 자료</h3><ul class="detail-basis-list">${evidenceReferences.map(reference => {
        const location = [reference.page_number ? `${reference.page_number}쪽` : '', reference.sheet ? `${reference.sheet}${reference.row ? ` ${reference.row}행` : ''}` : '', reference.section || ''].filter(Boolean).join(' · ');
        return `<li><strong>${escapeHtml(reference.filename)} · ${escapeHtml(reference.reference_id)}${location ? ` · ${escapeHtml(location)}` : ''}</strong><br><span>${escapeHtml(reference.summary || '')}</span>${reference.quote ? `<blockquote>${escapeHtml(reference.quote)}</blockquote>` : ''}</li>`;
      }).join('')}</ul>`
      : '';
    const calculationContent = calculations.length
      ? `<h3>Code 계산 결과</h3><ul>${calculations.map(calculation => `<li><strong>${escapeHtml(calculation.name)} · ${escapeHtml(calculation.status)}</strong>${calculation.formula ? `<br>${escapeHtml(calculation.formula)}` : ''}${calculation.result != null ? `<br>결과: ${escapeHtml(calculation.result)} ${escapeHtml(calculation.result_unit || '')}` : ''}${calculation.explanation ? `<small>${escapeHtml(calculation.explanation)}</small>` : ''}</li>`).join('')}</ul>`
      : '';
    const evidenceNotes = Array.isArray(item?.evidence_notes) ? item.evidence_notes : [];
    const findings = Array.isArray(item?.finding_assessments) ? item.finding_assessments : [];
    const findingContent = findings.length
      ? `<h3>검토 신호별 판단</h3><ul>${findings.map(finding => `<li><strong>${escapeHtml(finding.finding_id)} · ${escapeHtml(finding.disposition)}</strong><br>${escapeHtml(finding.rationale || '')}<small>근거: ${escapeHtml([...(finding.evidence_reference_ids || []), ...(finding.calculation_ids || [])].join(', ') || '없음')}</small></li>`).join('')}</ul>`
      : '';
    const missing = Array.isArray(item?.missing_items) ? item.missing_items : [];
    const questions = Array.isArray(item?.remaining_accounting_questions) ? item.remaining_accounting_questions : [];
    const uncertainties = Array.isArray(item?.uncertainties) ? item.uncertainties : [];
    const reasons = Array.isArray(item?.control_reasons) ? item.control_reasons : [];
    const failedChecks = (Array.isArray(item?.control_checks) ? item.control_checks : []).filter(check => check.passed === false);
    const controls = reasons.length || failedChecks.length
      ? `<h3>독립 검토 사유</h3><ul>${[...reasons, ...failedChecks.map(check => `${check.label}: ${check.message}`)].map(reason => `<li>${escapeHtml(reason)}</li>`).join('')}</ul>`
      : `<h3>독립 검토</h3><p>${escapeHtml(controlLabel(item?.control))}${item?.control === 'Pass' ? ' · 재작업 사유 없음' : ''}${item?.control_summary ? ` · ${escapeHtml(item.control_summary)}` : ''}</p>`;
    const path = item?.error_path || item?.result_path;
    return `<div class="full-run-detail-heading"><div><small>${escapeHtml(item?.case_id || '')}</small><h2 id="full-run-detail-title">${escapeHtml(item?.counterparty_name || 'Case 상세')}</h2></div><form method="dialog"><button aria-label="상세보기 닫기">닫기</button></form></div>
      <p class="detail-status"><strong>판정:</strong> Risk ${escapeHtml(item?.risk || '—')} · Evidence ${escapeHtml(item?.evidence || item?.evidence_status || '—')} · Status ${escapeHtml(item?.status || '—')} · 독립 검토 ${escapeHtml(controlLabel(item?.control))}</p>
      ${item?.detail_load_error ? `<p class="detail-empty">저장된 의견 상세를 불러오지 못했습니다: ${escapeHtml(item.detail_load_error)}</p>` : ''}
      ${item?.status === 'Pending' ? '<p class="detail-pending-note">필수 자료가 부족해 회계 결론을 내리지 않고 보류한 상태입니다. 이는 실행 오류가 아닙니다.</p>' : ''}${errorContent}
      ${item?.issue ? `<h3>검토 쟁점</h3><p>${escapeHtml(item.issue)}</p>` : ''}
      ${item?.opinion ? `<h3>회계 검토 의견 초안</h3><p>${escapeHtml(item.opinion)}</p>` : ''}
      ${item?.action ? `<h3>후속 조치</h3><p>${escapeHtml(item.action)}</p>` : ''}
      ${screeningContent}${basisContent}${findingContent}${requirementContent}${evidenceContent}${calculationContent}
      ${evidenceNotes.length ? `<h3>증빙 검토 메모</h3><ul>${evidenceNotes.map(note => `<li>${escapeHtml(note)}</li>`).join('')}</ul>` : ''}
      ${missing.length ? `<h3>부족한 자료</h3><ul>${missing.map(value => `<li>${escapeHtml(value)}</li>`).join('')}</ul>` : ''}
      ${questions.length ? `<h3>회계사 판단이 필요한 질문</h3><ul>${questions.map(value => `<li>${escapeHtml(value)}</li>`).join('')}</ul>` : ''}
      ${uncertainties.length ? `<h3>미확인 사항</h3><ul>${uncertainties.map(value => `<li>${escapeHtml(value)}</li>`).join('')}</ul>` : ''}${controls}
      ${path ? `<p class="detail-path"><strong>결과 파일:</strong> <code>${escapeHtml(path)}</code></p>` : ''}`;
  }
  function controlLabel(value) {
    return ({ Pass: '통과', Rework: '재작업 필요', NotRun: '미실행' })[value] || value || '—';
  }
  function caseHeading(item) {
    const title = item?.counterparty_name || item?.perspective || item?.case_id || '이름 정보 없음';
    const context = [item?.perspective, item?.amount != null ? `${Number(item.amount).toLocaleString('ko-KR')}원` : null]
      .filter(Boolean).filter(value => value !== title).join(' · ');
    return `<strong>${escapeHtml(title)}</strong>${context ? `<small>${escapeHtml(context)}</small>` : ''}<small class="case-id">${escapeHtml(item?.case_id || '')}</small>`;
  }
  function renderPanel(force = false) {
    const main = document.querySelector('#main');
    if (!main) return;
    if (!force && main.querySelector('#agent-api-panel')) return;
    main.querySelector('#agent-api-panel')?.remove();
    const panel = document.createElement('section');
    panel.id = 'agent-api-panel';
    panel.className = 'panel agent-api-panel';
    panel.innerHTML = `
      <div class="panel-heading">
        <div><span class="eyebrow">LIVE END-TO-END · STAGES 1–6</span><h2>전체 결산검토 프로세스</h2>
        <p>자료 정규화부터 회계 검토 의견 작성과 독립 검토까지 이어서 실행합니다.</p></div>
        <span class="badge">로컬 API</span>
      </div>
      <div class="agent-api-body">
        <section class="full-pipeline-run">
          <h3>전체 결산 검토 실행 · 1~6단계</h3>
          <p class="source">통합본의 <code>data/raw</code> 자료를 읽어 Stage 1~4와 Agent03·04를 차례로 실행합니다. 모든 후보 Case의 AI 검토가 진행되며 LLM 비용이 발생할 수 있습니다.</p>
          <div class="actions">
            <select class="full-run-source" aria-label="1·2단계 실행 방식">
              <option value="run" ${fullRunSource === 'run' ? 'selected' : ''}>원본 자료에서 1~6단계 전체 실행</option>
              <option value="snapshot" ${fullRunSource === 'snapshot' ? 'selected' : ''}>1·2단계 스냅샷을 재사용해 3~6단계 실행</option>
            </select>
            ${fullRunSource === 'snapshot' ? '<select class="full-run-pick" aria-label="스냅샷 번호"><option value="1">스냅샷 1</option><option value="2" selected>스냅샷 2</option><option value="3">스냅샷 3</option></select>' : ''}
            <button class="primary full-run-button" ${fullRunBusy || busy ? 'disabled' : ''}>${fullRunBusy ? '전체 프로세스 실행 중…' : '전체 프로세스 시작'}</button>
          </div>
          <div class="agent-api-message ${fullRunError ? 'error' : ''}" role="status" aria-live="polite">${escapeHtml(fullRunError || (fullRunState ? fullRunState.message : '실행하면 이번 run의 결과가 outputs/runs/에 저장됩니다.'))}</div>
          ${fullRunState ? `<div class="full-run-progress"><p><strong>${escapeHtml(runStatusLabel(fullRunState))}</strong>${fullRunState.total_cases ? (() => { const counts = runCounts(fullRunState); return ` · 처리 ${escapeHtml(counts.processed)} / ${escapeHtml(fullRunState.total_cases)}건 · 성공 ${escapeHtml(counts.succeeded)}건 · 실패 ${escapeHtml(counts.failed)}건`; })() : ''}</p>${pipelineStepper(fullRunState)}<p class="source"><strong>독립 검토</strong>는 회계 검토 초안의 근거와 논리, 위험·증빙·상태 판정이 맞는지 별도로 확인합니다. <strong>미실행</strong>은 검토가 끝나기 전에 실행이 중단됐다는 뜻이며, 회계상 판정이 아닙니다.</p>${fullRunState.pipeline_summary ? `<div class="agent-api-message"><strong>앞단 처리 요약</strong><br>${fullRunState.pipeline_summary.evidence_review ? `Stage 3 증빙: 준비 ${escapeHtml(fullRunState.pipeline_summary.evidence_review.ready ?? '—')} · 보류 ${escapeHtml(fullRunState.pipeline_summary.evidence_review.pending ?? '—')} · 실패 ${escapeHtml(fullRunState.pipeline_summary.evidence_review.failed ?? '—')}<br>` : ''}${fullRunState.pipeline_summary.calculation ? `Stage 4 계산: 완료 ${escapeHtml(fullRunState.pipeline_summary.calculation.completed ?? '—')} · 건너뜀 ${escapeHtml(fullRunState.pipeline_summary.calculation.skipped ?? '—')} · 실패 ${escapeHtml(fullRunState.pipeline_summary.calculation.failed ?? '—')}` : ''}</div>` : ''}${fullRunState.current_case ? `<p>현재 처리 중: ${escapeHtml(fullRunState.current_case)}</p>` : ''}${fullRunState.run_dir ? `<p>결과 폴더: <code>${escapeHtml(fullRunState.run_dir)}</code></p>` : ''}${fullRunState.results?.length ? `<div class="table-wrap"><table><thead><tr><th>거래처 · Case</th><th>Risk</th><th>Evidence</th><th>결과 상태</th><th>독립 검토</th><th>오류 내용</th></tr></thead><tbody>${fullRunState.results.map((item, index) => `<tr><td>${caseHeading(item)}</td><td>${escapeHtml(item.risk || '—')}</td><td>${escapeHtml(item.evidence || '—')}</td><td>${escapeHtml(item.status === 'Failed' ? '실행 실패' : item.status)}</td><td>${escapeHtml(controlLabel(item.control))}</td><td><button class="link-button case-detail-button" data-detail-index="${index}">상세보기</button></td></tr>`).join('')}</tbody></table></div>` : ''}</div>` : ''}
        </section>
        <dialog class="full-run-detail-dialog" aria-labelledby="full-run-detail-title"></dialog>
        <hr>
        <h3>개별 Case 회계 의견 작성 · 독립 검토</h3>
        <p class="source">통합 실행 후 <code>outputs/runs/&lt;run_id&gt;/handoffs/</code>에 생성된 Case별 <code>SCR-….json</code>을 선택하세요. <code>manifest.json</code>은 선택하지 않습니다. 기존 화면의 Case 목업은 Agent에 보내지 않습니다.</p>
        <div class="actions">
          <input class="agent-json-input" type="file" accept="application/json,.json" aria-label="Stages 2 to 4 handoff JSON">
          <button class="primary agent-run" ${busy || fullRunBusy ? 'disabled' : ''}>${busy ? '실행 중…' : '회계 의견 작성 → 독립 검토'}</button>
          ${latestResult ? '<button class="agent-download">결과 JSON 저장</button>' : ''}
        </div>
        <div class="agent-api-message ${error ? 'error' : ''}" role="status" aria-live="polite">${escapeHtml(message || '로컬 백엔드: 127.0.0.1:8000')}</div>
        ${latestResult ? `<div class="agent-api-result">
          <div class="badges"><span class="badge">${escapeHtml(latestResult.case_id)}</span>
            <span class="badge ${latestResult.accounting_review.risk.toLowerCase().replace(/\s/g, '')}">Risk · ${escapeHtml(latestResult.accounting_review.risk)}</span>
            <span class="badge ${latestResult.accounting_review.evidence.toLowerCase()}">Evidence · ${escapeHtml(latestResult.accounting_review.evidence)}</span>
            <span class="badge ${latestResult.accounting_review.status.toLowerCase()}">Status · ${escapeHtml(latestResult.accounting_review.status)}</span>
            <span class="badge ${latestResult.control_review.disposition === 'Pass' ? 'closed' : 'pending'}">Control · ${escapeHtml(latestResult.control_review.disposition)}</span>
          </div>
          <h3>Agent03 의견 초안</h3><p>${escapeHtml(latestResult.accounting_review.opinion)}</p>
          <p><strong>Action:</strong> ${escapeHtml(latestResult.accounting_review.action)}</p>
          ${(latestResult.accounting_review.finding_assessments || []).length ? `<h3>Stage 2 경고별 검토</h3><ul class="finding-assessment-list">${latestResult.accounting_review.finding_assessments.map(item => `<li><strong>${escapeHtml(item.finding_id)} · ${escapeHtml(item.disposition)}</strong><br>${escapeHtml(item.rationale)}<br><small>근거: ${escapeHtml([...(item.evidence_reference_ids || []), ...(item.calculation_ids || [])].join(', ') || '없음')}</small></li>`).join('')}</ul>` : ''}
          ${(latestResult.accounting_review.remaining_accounting_questions || []).length ? `<h3>회계사 판단 질문</h3><ul>${latestResult.accounting_review.remaining_accounting_questions.map(item => `<li>${escapeHtml(item)}</li>`).join('')}</ul>` : ''}
          <p><strong>사람 검토:</strong> ${escapeHtml(latestResult.human_decision)} · 허용 작업 ${escapeHtml((latestResult.allowed_actions || []).join(', ') || '없음')}</p>
          ${(latestResult.allowed_actions?.includes('Approve') || latestResult.allowed_actions?.includes('Reject')) ? '<label class="agent-approval-label">회계사 검토 메모 (선택)<textarea class="agent-approval-memo" maxlength="2000" placeholder="승인 또는 반려 사유"></textarea></label><div class="actions">' + (latestResult.allowed_actions?.includes('Approve') ? '<button class="primary agent-decision" data-decision="Approved">검토의견 승인 기록</button>' : '') + (latestResult.allowed_actions?.includes('Reject') ? '<button class="agent-decision" data-decision="Rejected">검토의견 반려 기록</button>' : '') + '</div>' : ''}
          <details><summary>독립 검토 점검 및 원본 응답 보기</summary><pre>${escapeHtml(JSON.stringify(latestResult, null, 2))}</pre></details>
        </div>` : ''}
      </div>`;
    main.append(panel);

    panel.querySelectorAll('.case-detail-button').forEach(button => {
      button.addEventListener('click', async () => {
        const item = fullRunState?.results?.[Number(button.dataset.detailIndex)];
        const dialog = panel.querySelector('.full-run-detail-dialog');
        if (!item || !dialog) return;
        dialog.innerHTML = `<p>저장된 회계 의견과 근거를 불러오는 중입니다…</p>`;
        dialog.showModal();
        let detailItem = item;
        // Older or still-running API processes may return only the table summary.
        // The saved review endpoint contains the full Agent03/04 payload without rerunning an LLM.
        if (fullRunState?.run_id && item.case_id && (!item.opinion || !item.basis_references)) {
          try {
            const response = await fetch(`/api/v1/agent-reviews/${encodeURIComponent(fullRunState.run_id)}/${encodeURIComponent(item.case_id)}`);
            if (response.ok) {
              const saved = await response.json();
              const draft = saved.accounting_review || {};
              const control = saved.control_review || {};
              detailItem = {
                ...item,
                issue: item.issue || draft.issue,
                opinion: item.opinion || draft.opinion,
                action: item.action || draft.action,
                basis_references: item.basis_references?.length ? item.basis_references : (draft.basis_references || []),
                finding_assessments: item.finding_assessments?.length ? item.finding_assessments : (draft.finding_assessments || []),
                remaining_accounting_questions: item.remaining_accounting_questions?.length ? item.remaining_accounting_questions : (draft.remaining_accounting_questions || []),
                uncertainties: item.uncertainties?.length ? item.uncertainties : (draft.uncertainties || []),
                selection_reason: item.selection_reason || saved.case?.selection_reason,
                screening_findings: item.screening_findings?.length ? item.screening_findings : (saved.case?.findings || []),
                control: item.control || control.disposition,
                control_reasons: item.control_reasons?.length ? item.control_reasons : (control.rework_requests || []),
                control_checks: item.control_checks?.length ? item.control_checks : (control.checks || []),
                control_summary: item.control_summary || control.accountant_handoff_summary,
              };
            } else detailItem = { ...item, detail_load_error: `검토 상세 API 응답 ${response.status}` };
          } catch (error) {
            detailItem = { ...item, detail_load_error: error.message };
          }
        }
        if (dialog.open) dialog.innerHTML = renderCaseDetail(detailItem);
      });
    });

    panel.querySelector('.full-run-source').addEventListener('change', event => {
      fullRunSource = event.target.value;
      renderPanel(true);
    });

    panel.querySelector('.full-run-button').addEventListener('click', async () => {
      fullRunSource = panel.querySelector('.full-run-source').value;
      const pick = fullRunSource === 'snapshot' ? Number(panel.querySelector('.full-run-pick').value) : null;
      fullRunBusy = true;
      fullRunError = '';
      fullRunState = null;
      renderPanel(true);
      try {
        const response = await fetch('/api/v1/full-runs', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source: fullRunSource, ...(pick ? { pick } : {}) }),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.detail?.message || `HTTP ${response.status}`);
        fullRunState = body;
        await pollFullRun(body.job_id);
      } catch (e) {
        fullRunBusy = false;
        fullRunError = `전체 실행을 시작하지 못했습니다: ${e.message}`;
        renderPanel(true);
      }
    });

    async function pollFullRun(jobId) {
      clearTimeout(fullRunTimer);
      try {
        const response = await fetch(`/api/v1/full-runs/${encodeURIComponent(jobId)}`);
        const body = await response.json();
        if (!response.ok) throw new Error(body.detail?.message || `HTTP ${response.status}`);
        fullRunState = body;
        renderPanel(true);
        if (['Completed', 'CompletedWithFailures', 'Failed'].includes(body.status)) {
          fullRunBusy = false;
          renderPanel(true);
          return;
        }
        fullRunTimer = setTimeout(() => pollFullRun(jobId), 2000);
      } catch (e) {
        fullRunBusy = false;
        fullRunError = `전체 실행 상태를 가져오지 못했습니다: ${e.message}`;
        renderPanel(true);
      }
    }

    panel.querySelector('.agent-run').addEventListener('click', async () => {
      const file = panel.querySelector('.agent-json-input').files?.[0];
      if (!file) {
        error = true;
        message = '통합 실행에서 생성한 Case별 handoff JSON 파일을 먼저 선택하세요.';
        renderPanel(true);
        return;
      }
      if (file.size > MAX_BYTES) {
        error = true;
        message = '입력 JSON은 4MB 이하여야 합니다.';
        renderPanel(true);
        return;
      }
      let input;
      try {
        input = JSON.parse(await file.text());
        const pkg = input.package || input;
        if (!['agent34.v1', 'agent34.v2'].includes(pkg.handoff_version) || !pkg.case?.case_id || !pkg.evidence_review || !pkg.calculation) {
          throw new Error('지원하지 않는 handoff 형식입니다. 최신 전체 실행에서 생성한 Case JSON을 선택하세요.');
        }
        input = { package: pkg };
      } catch (e) {
        error = true;
        message = `JSON 또는 handoff 형식 오류: ${e.message}`;
        renderPanel(true);
        return;
      }
      const signature = JSON.stringify(input);
      if (!pendingIdempotency || pendingIdempotency.signature !== signature) {
        pendingIdempotency = { signature, key: crypto.randomUUID() };
      }
      busy = true;
      error = false;
      message = `Case ${input.package.case.case_id}를 서버에 전달했습니다. LLM 호출이 진행될 수 있습니다.`;
      renderPanel(true);
      try {
        const response = await fetch(API_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Idempotency-Key': pendingIdempotency.key },
          body: JSON.stringify(input),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.detail?.message || `HTTP ${response.status}`);
        latestResult = body;
        pendingIdempotency = null;
        message = `완료 · ${body.case_id} · Control ${body.control_review.disposition}`;
        error = false;
      } catch (e) {
        message = `API 연결/실행 오류: ${e.message}. 통합 서버를 실행하고 http://127.0.0.1:8000 으로 접속했는지 확인하세요.`;
        error = true;
      } finally {
        busy = false;
        renderPanel(true);
      }
    });

    panel.querySelector('.agent-download')?.addEventListener('click', () => {
      const blob = new Blob([JSON.stringify(latestResult, null, 2)], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${latestResult.case_id}-agent03-04.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    panel.querySelectorAll('.agent-decision').forEach(button => button.addEventListener('click', async event => {
      const decision = event.currentTarget.dataset.decision;
      busy = true;
      error = false;
      message = `최신 Case 버전을 확인하고 ${decision === 'Approved' ? '승인' : '반려'} 기록을 저장하고 있습니다.`;
      renderPanel(true);
      try {
        const runId = encodeURIComponent(latestResult.run_id);
        const caseId = encodeURIComponent(latestResult.case_id);
        const response = await fetch(`${API_URL}/${runId}/${caseId}/decisions`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            expected_case_version: latestResult.case_version,
            decision,
            memo: panel.querySelector('.agent-approval-memo')?.value || '',
          }),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.detail?.message || `HTTP ${response.status}`);
        latestResult = body;
        message = `${decision === 'Approved' ? '승인' : '반려'} 기록 저장 · 업무 Status ${body.accounting_review.status} 유지`;
      } catch (e) {
        message = `승인 기록 오류: ${e.message}`;
        error = true;
      } finally {
        busy = false;
        renderPanel(true);
      }
    }));
  }

  const observer = new MutationObserver(() => renderPanel(false));
  const start = () => {
    const main = document.querySelector('#main');
    if (!main) return;
    observer.observe(main, { childList: true });
    renderPanel();
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
