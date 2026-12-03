(() => {
  "use strict";
  const cfg = window.ATECH_CONFIG;
  class ApiError extends Error {
    constructor(status, payload) {
      super(payload?.error?.message || "요청을 처리하지 못했습니다.");
      this.name = "ApiError";
      this.status = status;
      this.code = payload?.error?.code || "REQUEST_FAILED";
      this.details = payload?.error?.details || {};
      this.retryable = payload?.error?.retryable ?? status >= 500;
      this.traceId = payload?.trace_id || null;
    }
  }
  const segment = (x) => encodeURIComponent(x);
  function query(values = {}) {
    const q = new URLSearchParams();
    Object.entries(values).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") q.set(k, v);
    });
    return q.size ? "?" + q.toString() : "";
  }
  function absoluteUrl(url) {
    if (!url) return null;
    const base = cfg.apiBaseUrl.startsWith("http")
      ? new URL(cfg.apiBaseUrl).origin
      : location.origin;
    try {
      const u = new URL(url, base);
      return ["http:", "https:"].includes(u.protocol) ? u.href : null;
    } catch {
      return null;
    }
  }
  async function request(path, options = {}) {
    if (cfg.mode !== "live")
      throw new ApiError(0, {
        error: { code: "CONFIG_ERROR", message: "API 실행 모드를 확인하세요." },
      });
    const controller = new AbortController(),
      timeout = setTimeout(() => controller.abort(), cfg.timeoutMs),
      headers = { Accept: "application/json" },
      init = {
        method: options.method || "GET",
        credentials: cfg.credentials,
        signal: controller.signal,
        headers,
      };
    if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;
    if (options.body instanceof FormData) init.body = options.body;
    else if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    try {
      const response = await fetch(cfg.apiBaseUrl.replace(/\/$/, "") + path, init);
      if (!response.ok) {
        let payload;
        try {
          payload = await response.json();
        } catch {
          payload = { error: { message: `요청 실패 (${response.status})` } };
        }
        throw new ApiError(response.status, payload);
      }
      if (options.blob) return await response.blob();
      if (response.status === 204) return null;
      return await response.json();
    } catch (e) {
      if (e instanceof ApiError) throw e;
      throw new ApiError(0, {
        error: {
          code: e.name === "AbortError" ? "REQUEST_TIMEOUT" : "NETWORK_ERROR",
          message:
            e.name === "AbortError"
              ? "응답 시간이 초과되었습니다."
              : "서버에 연결할 수 없습니다. 주소와 연결 상태를 확인하세요.",
          retryable: true,
        },
      });
    } finally {
      clearTimeout(timeout);
    }
  }
  const casePath = (run, caseId) => `/runs/${segment(run)}/cases/${segment(caseId)}`;
  window.ATECH_API = {
    ApiError,
    request,
    absoluteUrl,
    newKey: () => globalThis.crypto?.randomUUID?.() || Date.now() + "-" + Math.random(),
    getSettings: () => request("/settings"),
    listDatasets: (page = 1) => request("/datasets" + query({ page, page_size: 50 })),
    createDataset: (body) => request("/datasets", { method: "POST", body }),
    setArchived: (id, archived) =>
      request("/datasets/" + segment(id), { method: "PATCH", body: { archived } }),
    getDataset: (id) => request("/datasets/" + segment(id)),
    deleteDataset: (id) => request("/datasets/" + segment(id), { method: "DELETE" }),
    uploadFiles: (id, files) => {
      const body = new FormData();
      files.forEach((f) => body.append("files", f));
      body.append(
        "relative_paths",
        JSON.stringify(files.map((f) => f.webkitRelativePath || f.name)),
      );
      return request(`/datasets/${segment(id)}/files`, { method: "POST", body });
    },
    getLedgers: (id, type, page = 1) =>
      request(`/datasets/${segment(id)}/ledgers` + query({ type, page, page_size: 50 })),
    createManifest: (id, date) =>
      request(`/datasets/${segment(id)}/manifests`, {
        method: "POST",
        body: { closing_date: date },
      }),
    startRun: (manifestId, key) =>
      request("/runs", { method: "POST", body: { manifest_id: manifestId }, idempotencyKey: key }),
    listRuns: (id, page = 1) => request("/runs" + query({ dataset_id: id, page, page_size: 20 })),
    getRun: (id) => request("/runs/" + segment(id)),
    getMonthly: (id) => request(`/runs/${segment(id)}/monthly`),
    getCustomers: (id) => request(`/runs/${segment(id)}/customers`),
    retryRun: (id, key) =>
      request(`/runs/${segment(id)}/retry`, { method: "POST", body: {}, idempotencyKey: key }),
    listCases: (id, params) =>
      request(
        `/runs/${segment(id)}/cases` + query({ ...params, page_size: params.page_size || 20 }),
      ),
    saveReview: (run, id, body) => request(casePath(run, id) + "/review", { method: "PUT", body }),
    markReceived: (run, id) =>
      request(casePath(run, id) + "/received", { method: "POST", body: {} }),
    setFlag: (run, id, flag) =>
      request(casePath(run, id) + "/flag", { method: "PUT", body: { flag } }),
    getCase: (run, id, version) => request(casePath(run, id) + query({ version })),
    closeRun: (run) => request(`/runs/${segment(run)}/close`, { method: "POST", body: {} }),
    decide: (run, id, body, key) =>
      request(casePath(run, id) + "/decisions", { method: "POST", body, idempotencyKey: key }),
    getPage: (id, page) => request(`/files/${segment(id)}/pages/${page}`),
    createRequest: (body) => request("/requests", { method: "POST", body }),
    listRequests: (id, page = 1) =>
      request("/requests" + query({ dataset_id: id, page, page_size: 20 })),
    recordSent: (id, body) =>
      request(`/requests/${segment(id)}/sent-record`, { method: "POST", body }),
    activity: (id, page = 1) =>
      request(`/runs/${segment(id)}/activity` + query({ page, page_size: 50 })),
    exportRun: (id, format) =>
      request(`/runs/${segment(id)}/export` + query({ format }), { blob: true }),
  };
})();
