(() => {
  "use strict";
  const seed = window.ATECH_MOCK_SEED,
    cfg = window.ATECH_CONFIG,
    KEY = "atech.mock-server.v3";
  const copy = (x) => JSON.parse(JSON.stringify(x)),
    now = () => new Date().toISOString();
  const initial = () => ({
    datasets: { [seed.dataset.dataset_id]: copy(seed.dataset) },
    manifests: {},
    runs: {},
    cases: {},
    requests: [],
    activity: [],
    receipts: {},
    sequence: 0,
  });
  let db;
  try {
    db = JSON.parse(localStorage.getItem(KEY)) || initial();
  } catch {
    db = initial();
  }
  const persist = () => {
    try {
      localStorage.setItem(KEY, JSON.stringify(db));
    } catch {}
  };
  const sync = () => {
    try {
      const saved = localStorage.getItem(KEY);
      if (saved) db = JSON.parse(saved);
    } catch {}
  };
  function fail(status, code, message, details = {}) {
    throw {
      status,
      payload: {
        error: { code, message, details, retryable: status >= 500 },
        trace_id: "mock-" + Date.now(),
      },
    };
  }
  function id(prefix) {
    return prefix + "-" + (++db.sequence).toString().padStart(3, "0");
  }
  function get(map, key) {
    if (!map[key]) fail(404, "NOT_FOUND", "자료 또는 결과를 찾을 수 없습니다.");
    return map[key];
  }
  function list(items, q) {
    const page = Math.max(1, Number(q.page) || 1),
      size = Math.max(1, Math.min(200, Number(q.page_size) || 20));
    return {
      items: copy(items.slice((page - 1) * size, page * size)),
      total: items.length,
      page,
      page_size: size,
    };
  }
  function event(run, caseId, message) {
    db.activity.unshift({
      activity_id: id("activity"),
      occurred_at: now(),
      actor_type: "Workflow",
      actor_id: "mock",
      event_type: "MockEvent",
      run_id: run || null,
      case_id: caseId || null,
      case_version: null,
      message,
    });
  }
  // 회계사 쪽 단계: 결정했으면 완료, 요청을 보냈으면 자료 대기, 아니면 할 일
  const waiting = new Set(),
    reviews = new Map();
  function staged(c) {
    const stage = ["Approved", "Rejected", "NotRequired"].includes(c.human_decision)
      ? "Done"
      : waiting.has(c.run_id + "|" + c.case_id)
        ? "Waiting"
        : "Todo";
    const r = reviews.get(c.run_id + "|" + c.case_id);
    const reason = c.adjustment_amount_krw
      ? "Adjust"
      : c.case_id.startsWith("1번-자료요청") || (c.missing_items || []).length
        ? "Data"
        : /^[01]번-/.test(c.case_id)
          ? "Link"
          : "Judge";
    return {
      ...c,
      stage,
      reason,
      reviewer_memo: r ? r.memo || "" : "",
      reviewer_adjustment_krw: r ? r.adjustment_amount_krw : c.adjustment_amount_krw,
    };
  }
  function current(runId, caseId) {
    const versions = get(db.cases, runId)[caseId];
    if (!versions) fail(404, "NOT_FOUND", "Case가 없습니다.");
    return versions[versions.length - 1];
  }
  function check(c, version) {
    if (c.case_version !== version)
      fail(409, "CASE_VERSION_CONFLICT", "최신 검토 결과를 확인해 주세요.", {
        expected_version: version,
        latest_version: c.case_version,
      });
  }
  function advanceRun(r) {
    if (r.status !== "Running") return;
    const index = Math.min(
      8,
      Math.floor(((Date.now() - r._startedMs) / cfg.mockRunDurationMs) * 8),
    );
    r.steps.forEach((s, i) => {
      s.status = i < index ? "Completed" : i === index ? "Running" : "Queued";
    });
    if (index === 8) {
      r.status = "Completed";
      r.graph_state = "WaitingHuman";
      r.finished_at = now();
      db.cases[r.run_id] = {};
      const sources = r.dataset_id === seed.dataset.dataset_id ? seed.cases : [];
      for (const source of sources) {
        const c = copy(source);
        c.run_id = r.run_id;
        c.version_history[0].created_at = now();
        db.cases[r.run_id][c.case_id] = [c];
      }
      const d = get(db.datasets, r.dataset_id);
      r.counts = {
        total_transactions: d.ledger_counts.sales + d.ledger_counts.expenses,
        selected_transactions: sources.reduce((n, c) => n + c.linked_transaction_count, 0),
        not_selected_transactions:
          d.ledger_counts.sales +
          d.ledger_counts.expenses -
          sources.reduce((n, c) => n + c.linked_transaction_count, 0),
        case_count: sources.length,
        review: sources.filter((c) => c.status === "Review").length,
        pending: sources.filter((c) => c.status === "Pending").length,
        closed: sources.filter((c) => c.status === "Closed").length,
        failed_cases: 0,
      };
      event(
        r.run_id,
        null,
        sources.length
          ? "실행 완료 · 목업 검토 결과 생성"
          : "접수 흐름 완료 · 파일 내용 미분석, 검토 결과 없음",
      );
    }
  }
  function publicValue(obj) {
    const d = copy(obj);
    for (const k of Object.keys(d)) if (k.startsWith("_")) delete d[k];
    return d;
  }
  function exportRun(r, format) {
    if (r.status !== "Completed") fail(409, "INVALID_STATE", "완료된 실행만 내보낼 수 있습니다.");
    const cs = Object.keys(db.cases[r.run_id]).map((k) => copy(current(r.run_id, k)));
    let text, type;
    if (format === "csv") {
      const cell = (v) =>
        '"' +
        String(v ?? "")
          .replace(/^[=+@-]/, "'$&")
          .replace(/"/g, '""') +
        '"';
      const rows = [
        [
          "Case ID",
          "거래처",
          "거래합계(원)",
          "조정후보(원)",
          "Risk",
          "Evidence",
          "Status",
          "Action",
          "버전",
          "사람 결정",
        ],
        ...cs.map((c) => [
          c.case_id,
          c.customer_name,
          c.transaction_amount_krw,
          c.adjustment_amount_krw,
          c.risk,
          c.evidence,
          c.status,
          c.action,
          c.case_version,
          c.human_decision,
        ]),
      ];
      text = "\uFEFF" + rows.map((r) => r.map(cell).join(",")).join("\r\n");
      type = "text/csv;charset=utf-8";
    } else {
      text = JSON.stringify(
        {
          mode: "mock",
          run_id: r.run_id,
          closing_date: get(db.datasets, r.dataset_id).closing_date,
          results: cs.filter((c) => c.status !== "Pending"),
          pending: cs.filter((c) => c.status === "Pending"),
          failed: [],
          requests: db.requests.filter((q) => q.run_id === r.run_id),
        },
        null,
        2,
      );
      type = "application/json";
    }
    return new Blob([text], { type });
  }
  async function request(path, opts = {}) {
    await new Promise((r) => setTimeout(r, cfg.mockLatencyMs));
    sync();
    Object.values(db.runs).forEach(advanceRun);
    const u = new URL(path, "http://mock.local"),
      q = Object.fromEntries(u.searchParams),
      parts = u.pathname.split("/").filter(Boolean).map(decodeURIComponent),
      method = opts.method || "GET",
      body = opts.body || {},
      key = opts.idempotencyKey ? method + " " + u.pathname + " " + opts.idempotencyKey : null;
    if (key && db.receipts[key]) {
      if (db.receipts[key].body !== JSON.stringify(body))
        fail(409, "IDEMPOTENCY_CONFLICT", "동일 키로 다른 요청을 보낼 수 없습니다.");
      return copy(db.receipts[key].result);
    }
    let result;
    if (parts[0] === "settings") result = { closing_date: cfg.closingDate || "2026-12-31" };
    else if (parts[0] === "datasets") {
      if (parts.length === 1 && method === "GET") {
        const runs = Object.values(db.runs).reverse();
        result = list(
          Object.values(db.datasets).map((d) => {
            const mine = runs.filter((r) => r.dataset_id === d.dataset_id);
            return {
              dataset_id: d.dataset_id,
              client_name: d.client_name,
              closing_date: d.closing_date,
              archived: Boolean(d.archived),
              file_count: d.files.length,
              run_count: mine.length,
              latest_run: mine[0] ? publicValue(mine[0]) : null,
              updated_at: mine[0]?.started_at || null,
            };
          }),
          q,
        );
      } else if (parts.length === 1 && method === "POST") {
        const did = id("dataset");
        db.datasets[did] = {
          dataset_id: did,
          client_name: body.client_name,
          closing_date: body.closing_date,
          files: [],
          excluded_files: [],
          ledger_counts: { sales: 0, expenses: 0 },
          financial_summary: [],
          monthly_sales: [],
        };
        result = {
          dataset_id: did,
          client_name: body.client_name,
          closing_date: body.closing_date,
        };
      } else {
        const d = get(db.datasets, parts[1]);
        if (parts.length === 2 && method === "PATCH") {
          d.archived = Boolean(body.archived);
          result = d;
        } else if (parts.length === 2) result = d;
        else if (parts[2] === "ledgers") {
          if (!["sales", "expenses"].includes(q.type))
            fail(400, "INVALID_INPUT", "원장 종류를 확인하세요.");
          result = list(d.dataset_id === seed.dataset.dataset_id ? seed.ledgers[q.type] : [], q);
        } else if (parts[2] === "manifests" && method === "POST") {
          if (!d.files.length) fail(409, "INVALID_STATE", "먼저 결산자료를 등록하세요.");
          const mid = id("manifest");
          result = {
            manifest_id: mid,
            dataset_id: d.dataset_id,
            closing_date: body.closing_date,
            files: d.files.map((f) => ({ file_id: f.file_id, sha256: f.sha256 })),
            excluded_files: d.excluded_files,
            rule_version: "mock-v1",
            prompt_version: "mock-v1",
            model: "mock / AI 미연결",
            created_at: now(),
          };
          db.manifests[mid] = copy(result);
        } else if (parts[2] === "files" && method === "POST") {
          result = { accepted: [], excluded: [], errors: [] };
          const uploads = body.getAll("files"),
            paths = JSON.parse(body.get("relative_paths") || "[]");
          uploads.forEach((f, i) => {
            const name = f.name.normalize("NFC"),
              relative = (paths[i] || name).normalize("NFC");
            if (
              relative.split("/").some((p) => p.startsWith(".") || p === "_강사용") ||
              name.startsWith("~$") ||
              /Ground_Truth/i.test(name)
            ) {
              result.excluded.push({ name, reason: "실행 입력 제외 자료" });
              return;
            }
            if (!/\.(pdf|xlsx)$/i.test(name)) {
              result.errors.push({
                name,
                code: "UNSUPPORTED_FILE_TYPE",
                message: "PDF 또는 XLSX만 지원합니다.",
              });
              return;
            }
            let stored = d.files.find((x) => x.relative_path === relative);
            if (!stored) {
              stored = {
                file_id: id("file-added"),
                name,
                relative_path: relative,
                kind: /\.pdf$/i.test(name) ? "PDF" : "XLSX",
                category: /원장/.test(name)
                  ? "Ledger"
                  : /재무요약/.test(name)
                    ? "FinancialSummary"
                    : /계약/.test(name)
                      ? "Contract"
                      : "Evidence",
                parse_status: "Queued",
                page_count: null,
                content_url: null,
                sha256: null,
                error: null,
              };
              d.files.push(stored);
            }
            result.accepted.push(copy(stored));
          });
          event(null, null, `자료 ${result.accepted.length}개 목업 접수 · 파일 내용 미분석`);
        }
      }
    } else if (parts[0] === "runs") {
      if (parts.length === 1 && method === "GET")
        result = list(
          Object.values(db.runs)
            .filter((r) => !q.dataset_id || r.dataset_id === q.dataset_id)
            .reverse()
            .map(publicValue),
          q,
        );
      else if (parts.length === 1 && method === "POST") {
        const m = get(db.manifests, body.manifest_id);
        const rid = id("run");
        const r = {
          run_id: rid,
          dataset_id: m.dataset_id,
          manifest_id: m.manifest_id,
          status: "Running",
          started_at: now(),
          finished_at: null,
          steps: copy(seed.steps).map((s) => ({
            ...s,
            status: "Queued",
            attempt: 1,
            message: "목업 시나리오",
          })),
          counts: {},
          error: null,
          retryable: false,
          _startedMs: Date.now(),
        };
        db.runs[rid] = r;
        event(rid, null, "새 실행 시작");
        result = publicValue(r);
      } else {
        const r = get(db.runs, parts[1]);
        if (parts.length === 2) result = publicValue(r);
        else if (parts[2] === "retry" && method === "POST") {
          if (r.status !== "Failed" || !r.retryable)
            fail(409, "INVALID_STATE", "재시도할 수 없는 실행입니다.");
          r.status = "Running";
          r.error = null;
          r.finished_at = null;
          r.retryable = false;
          r._startedMs = Date.now() - (cfg.mockRunDurationMs * 3) / 8;
          r.steps[3].attempt++;
          event(r.run_id, null, "실패 단계부터 재시도");
          result = publicValue(r);
        } else if (parts[2] === "activity")
          result = list(
            db.activity.filter((l) => l.run_id === r.run_id),
            q,
          );
        else if (parts[2] === "export") result = exportRun(r, q.format);
        else if (parts[2] === "customers") {
          // 요약의 거래처 집중도: 원장 거래처별 합계, 금액 큰 순
          const groups = {};
          if (r.dataset_id === seed.dataset.dataset_id)
            for (const type of ["sales", "expenses"])
              for (const t of seed.ledgers[type]) {
                const g = (groups[type + ":" + (t.customer_code || t.customer_name)] ||= {
                  ledger_type: type,
                  customer_code: t.customer_code,
                  customer_name: t.customer_name,
                  amount_krw: 0,
                  count: 0,
                });
                g.amount_krw += t.amount_krw;
                g.count++;
              }
          result = { items: Object.values(groups).sort((a, b) => b.amount_krw - a.amount_krw) };
        } else if (parts[2] === "monthly") {
          // 요약의 월별 거래: 그 실행 데이터셋 원장을 달별로 합친다
          const months = {};
          if (r.dataset_id === seed.dataset.dataset_id)
            for (const type of ["sales", "expenses"])
              for (const t of seed.ledgers[type]) {
                const m = (months[String(t.date).slice(0, 7)] ||= {
                  sales_krw: 0,
                  sales_count: 0,
                  expenses_krw: 0,
                  expenses_count: 0,
                });
                m[type + "_krw"] += t.amount_krw;
                m[type + "_count"]++;
              }
          result = {
            items: Object.keys(months)
              .sort()
              .map((month) => ({ month, ...months[month] })),
          };
        } else if (parts[2] === "close" && method === "POST") {
          // 검토 마감: 남은 검토(미결 · 자료 대기)가 없을 때만, 마감하면 저장 끝
          if (r.graph_state !== "WaitingHuman")
            fail(409, "INVALID_STATE", "마감할 수 있는 검토가 아닙니다.");
          const left = Object.keys(db.cases[r.run_id] || {})
            .map((k) => staged(current(r.run_id, k)))
            .filter((c) => c.stage !== "Done").length;
          if (left)
            fail(409, "INVALID_STATE", `남은 검토가 ${left}건 있습니다.`, { remaining: left });
          r.graph_state = "Saved";
          event(r.run_id, null, "검토 마감");
          result = publicValue(r);
        } else if (parts[2] === "cases") {
          if (!db.cases[r.run_id]) fail(409, "INVALID_STATE", "완료된 Case 결과가 없습니다.");
          if (parts.length === 3) {
            let cs = Object.keys(db.cases[r.run_id]).map((k) => current(r.run_id, k));
            cs = cs.filter(
              (c) =>
                (!q.status || c.status === q.status) &&
                (!q.stage || staged(c).stage === q.stage) &&
                (!q.q ||
                  `${c.customer_name} ${c.case_id} ${c.issue}`
                    .toLowerCase()
                    .includes(q.q.toLowerCase())),
            );
            cs = cs.map(staged);
            const rank = {
              risk: { High: 3, Medium: 2, Low: 1 },
              evidence: { Sufficient: 2, Insufficient: 1 },
              stage: { Todo: 0, Waiting: 1, Done: 2 },
              decision: { Awaiting: 0, Approved: 1, Rejected: 2, NotRequired: 3 },
              reason: { Adjust: 4, Judge: 3, Data: 2, Link: 1 },
            };
            const key = {
              customer: (c) => c.customer_name || "",
              amount: (c) => c.transaction_amount_krw || 0,
              risk: (c) => rank.risk[c.risk] || 0,
              evidence: (c) => rank.evidence[c.evidence] || 0,
              stage: (c) => rank.stage[c.stage],
              decision: (c) => rank.decision[c.human_decision] || 0,
              reason: (c) => rank.reason[c.reason],
              progress: (c) => rank.stage[c.stage] * 10 + (rank.decision[c.human_decision] || 0),
            }[q.sort];
            if (key) {
              const desc = String(q.desc) === "true";
              cs.sort((a, b) => {
                const x = key(a),
                  y = key(b),
                  order = typeof x === "number" ? x - y : String(x).localeCompare(String(y), "ko");
                return desc ? -order : order;
              });
            }
            result = list(cs, q);
          } else {
            const c = current(r.run_id, parts[3]);
            if (parts.length === 4) {
              result = q.version
                ? db.cases[r.run_id][c.case_id].find((c) => c.case_version === Number(q.version))
                : c;
              if (!result) fail(404, "NOT_FOUND", "해당 버전이 없습니다.");
              result = staged(result);
            } else if (parts[4] === "review" && method === "PUT") {
              if (staged(c).stage === "Done") fail(409, "INVALID_STATE", "완료한 건입니다.");
              reviews.set(r.run_id + "|" + c.case_id, body);
              result = staged(c);
            } else if (parts[4] === "received" && method === "POST") {
              waiting.delete(r.run_id + "|" + c.case_id);
              for (const q of db.requests)
                if (q.run_id === r.run_id && q.case_id === c.case_id && q.status === "Sent")
                  Object.assign(q, { status: "Received", received_at: now() });
              result = staged(c);
            } else if (parts[4] === "flag" && method === "PUT") {
              if (body.flag && !["red", "yellow", "green", "gray"].includes(body.flag))
                fail(400, "INVALID_INPUT", "플래그 색을 확인하세요.");
              for (const v of db.cases[r.run_id][c.case_id]) v.flag = body.flag || null;
              result = { case_id: c.case_id, flag: body.flag || null };
            } else if (parts[4] === "decisions" && method === "POST") {
              check(c, body.expected_case_version);
              if (!c.allowed_actions.includes(body.decision === "Approved" ? "Approve" : "Reject"))
                fail(409, "INVALID_STATE", "현재 상태에서 할 수 없는 결정입니다.");
              if (body.decision === "Approved") {
                c.human_decision = "Approved";
                c.human_review = {
                  decision: "Approved",
                  case_version: c.case_version,
                  memo: body.memo || "",
                  reviewer_id: "mock-reviewer",
                  decided_at: now(),
                };
                event(r.run_id, c.case_id, "검토의견 승인 · Status 유지");
                result = c;
              } else if (body.decision === "Rejected") {
                if (!body.memo?.trim()) fail(400, "INVALID_INPUT", "반려 사유가 필요합니다.");
                c.human_decision = "Rejected";
                c.human_review = {
                  decision: "Rejected",
                  case_version: c.case_version,
                  memo: body.memo,
                  reviewer_id: "mock-reviewer",
                  decided_at: now(),
                };
                event(r.run_id, c.case_id, "반려 기록");
                result = c;
              } else fail(400, "INVALID_INPUT", "결정 값을 확인하세요.");
            }
          }
        }
      }
    } else if (parts[0] === "files") {
      const f = Object.values(db.datasets)
        .flatMap((d) => d.files)
        .find((f) => f.file_id === parts[1]);
      if (!f) fail(404, "NOT_FOUND", "파일이 없습니다.");
      if (parts[2] === "pages") {
        const text = seed.pages[f.file_id]?.[Number(parts[3]) - 1];
        if (text === undefined) fail(404, "NOT_FOUND", "원문 페이지가 없습니다.");
        result = { file_id: f.file_id, page_number: Number(parts[3]), text };
      }
    } else if (parts[0] === "requests") {
      if (parts.length === 1 && method === "GET") {
        const mine = db.requests.filter(
          (r) =>
            (!q.dataset_id || r.dataset_id === q.dataset_id) &&
            (!q.status || r.status === q.status),
        );
        // waiting: 보냈고 자료를 아직 못 받은 요청 (사이드바 숫자)
        result = { ...list(mine, q), waiting: mine.filter((r) => r.status === "Sent").length };
      } else if (parts.length === 1 && method === "POST") {
        const c = current(body.run_id, body.case_id);
        check(c, body.expected_case_version);
        if (!body.required_items?.length || !body.reason?.trim())
          fail(400, "INVALID_INPUT", "필요 자료와 사유를 입력하세요.");
        const r = {
          request_id: id("request"),
          dataset_id: get(db.runs, body.run_id).dataset_id,
          run_id: body.run_id,
          case_id: body.case_id,
          case_version: c.case_version,
          required_items: body.required_items,
          reason: body.reason,
          status: "Draft",
          created_at: now(),
          sent_at: null,
          note: null,
        };
        db.requests.unshift(r);
        event(body.run_id, body.case_id, "추가자료 요청 초안 저장");
        result = r;
      } else if (parts[2] === "sent-record" && method === "POST") {
        const r = db.requests.find((r) => r.request_id === parts[1]);
        if (!r) fail(404, "NOT_FOUND", "요청이 없습니다.");
        r.status = "Sent";
        waiting.add(r.run_id + "|" + r.case_id);
        r.sent_at = body.sent_at;
        r.note = body.note || null;
        event(r.run_id, r.case_id, "외부 발송 완료 기록");
        result = r;
      }
    }
    if (result === undefined) fail(404, "NOT_FOUND", "목업 API 경로가 없습니다.");
    if (key && !(result instanceof Blob))
      db.receipts[key] = { body: JSON.stringify(body), result: copy(result) };
    persist();
    return result instanceof Blob ? result : copy(result);
  }
  window.ATECH_MOCK_API = {
    request,
    reset() {
      db = initial();
      persist();
    },
    simulateRunFailure(runId) {
      sync();
      const r = get(db.runs, runId);
      r.status = "Failed";
      r.retryable = true;
      r.finished_at = now();
      r.steps[3].status = "Failed";
      r.error = {
        code: "AGENT_TIMEOUT",
        message: "Evidence 단계 타임아웃 시뮬레이션",
        retryable: true,
        details: {},
      };
      event(runId, null, "목업 실행 실패");
      persist();
    },
    // 테스트용: 남은 Case를 모두 검토 완료로 (예전 목업 Case는 판단 보류에서 승인이 막혀 있음. 실제 서버는 늘 승인 가능)
    approveAll(runId) {
      sync();
      for (const k of Object.keys(db.cases[runId] || {})) {
        const c = current(runId, k);
        if (staged(c).stage !== "Done") c.human_decision = "Approved";
      }
      persist();
    },
    storageKey: KEY,
  };
})();
