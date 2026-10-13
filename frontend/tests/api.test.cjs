// Contract and state-transition checks; no browser or real backend required.
const fs = require("node:fs"),
  vm = require("node:vm"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const base = path.resolve(__dirname, ".."),
  storage = new Map();
const localStorage = {
  getItem: (k) => storage.get(k) || null,
  setItem: (k, v) => storage.set(k, v),
};
const ctx = {
  window: {},
  localStorage,
  URL,
  URLSearchParams,
  FormData,
  Blob,
  AbortController,
  crypto: require("node:crypto").webcrypto,
  setTimeout,
  clearTimeout,
  location: { origin: "http://frontend.local" },
  console,
};
vm.createContext(ctx);
for (const file of ["config.js", "tests/fixtures/mock-data.js"])
  vm.runInContext(fs.readFileSync(path.join(base, file), "utf8"), ctx);
ctx.window.ATECH_CONFIG = {
  ...ctx.window.ATECH_CONFIG,
  mode: "live",
  mockLatencyMs: 0,
  mockRunDurationMs: 30,
  mockJobDurationMs: 150,
};
for (const file of ["tests/fixtures/mock-api.js", "api.js"])
  vm.runInContext(fs.readFileSync(path.join(base, file), "utf8"), ctx);
require("./fixtures/fetch-adapter.cjs")(ctx);
const api = ctx.window.ATECH_API,
  mock = ctx.window.ATECH_MOCK_API,
  wait = (ms) => new Promise((r) => setTimeout(r, ms)),
  err = (code) => (e) => e.code === code;
(async () => {
  assert.equal(ctx.window.ATECH_CONFIG.datasetId, null);
  const empty = await api.createDataset({ client_name: "신규 기업", closing_date: "2026-12-31" });
  assert.equal((await api.getDataset(empty.dataset_id)).files.length, 0);
  assert.equal((await api.getLedgers(empty.dataset_id, "sales")).total, 0);
  assert.equal((await api.listRuns(empty.dataset_id)).total, 0);
  await assert.rejects(api.createManifest(empty.dataset_id, "2026-12-31"), err("INVALID_STATE"));
  const incoming = await api.uploadFiles(empty.dataset_id, [
    new File(["test"], "계약서.pdf"),
    new File(["test"], "memo.txt"),
    new File(["test"], "~$원장.xlsx"),
  ]);
  assert.equal(incoming.accepted.length, 1);
  assert.equal(incoming.errors.length, 1);
  assert.equal(incoming.excluded.length, 1);
  const uploaded = await api.getDataset(empty.dataset_id);
  assert.equal(uploaded.files.length, 1);
  assert.equal(uploaded.financial_summary.length, 0);
  assert.equal(uploaded.monthly_sales.length, 0);
  assert.equal(uploaded.files[0].parse_status, "Queued");
  const uploadedManifest = await api.createManifest(empty.dataset_id, "2026-12-31");
  const uploadedRun = await api.startRun(uploadedManifest.manifest_id, api.newKey());
  await wait(180);
  assert.equal((await api.getRun(uploadedRun.run_id)).status, "Completed");
  assert.equal((await api.listCases(uploadedRun.run_id, {})).total, 0);
  console.log(
    "PASS: empty entry, upload classification, no fabricated ledger/financial/results, empty execution gate",
  );
  const dataset = await api.getDataset("dataset-example-001");
  assert.equal(dataset.files.length, 13);
  const m = await api.createManifest(dataset.dataset_id, dataset.closing_date),
    key = api.newKey();
  const run = await api.startRun(m.manifest_id, key);
  assert.equal((await api.startRun(m.manifest_id, key)).run_id, run.run_id);
  mock.simulateRunFailure(run.run_id);
  assert.equal((await api.getRun(run.run_id)).status, "Failed");
  await api.retryRun(run.run_id, api.newKey());
  await wait(180);
  assert.equal((await api.getRun(run.run_id)).status, "Completed");
  const list = await api.listCases(run.run_id, {});
  assert.equal(list.total, 4);
  assert.equal((await api.listCases(run.run_id, { status: "Pending" })).total, 1);
  assert.equal((await api.listCases(run.run_id, { q: "B전자" })).total, 1);
  const b = list.items.find((c) => c.customer_code === "B001");
  assert.equal(b.transaction_amount_krw, 5800000000);
  assert.equal(b.adjustment_amount_krw, 174000000);
  const decisionKey = api.newKey();
  await api.decide(
    run.run_id,
    b.case_id,
    { expected_case_version: 1, decision: "Approved", memo: "확인", return_stage: null },
    decisionKey,
  );
  await api.decide(
    run.run_id,
    b.case_id,
    { expected_case_version: 1, decision: "Approved", memo: "확인", return_stage: null },
    decisionKey,
  );
  let c = await api.getCase(run.run_id, b.case_id);
  assert.equal(c.status, "Review");
  assert.equal(c.human_decision, "Approved");
  await assert.rejects(
    api.decide(
      run.run_id,
      b.case_id,
      { expected_case_version: 1, decision: "Rejected", memo: "", return_stage: "Evidence" },
      api.newKey(),
    ),
    err("INVALID_INPUT"),
  );
  const job = await api.decide(
    run.run_id,
    b.case_id,
    {
      expected_case_version: 1,
      decision: "Rejected",
      memo: "범위 재확인",
      return_stage: "Calculation",
    },
    api.newKey(),
  );
  assert.equal((await api.getCase(run.run_id, b.case_id)).processing_state, "Reprocessing");
  await assert.rejects(
    api.decide(
      run.run_id,
      b.case_id,
      { expected_case_version: 1, decision: "Approved", memo: "", return_stage: null },
      api.newKey(),
    ),
    err("CASE_BUSY"),
  );
  await wait(180);
  assert.equal((await api.getJob(job.job_id)).result_case_version, 2);
  c = await api.getCase(run.run_id, b.case_id);
  assert.equal(c.human_decision, "Awaiting");
  assert.equal(c.case_version, 2);
  assert.equal((await api.getCase(run.run_id, b.case_id, 1)).human_decision, "Rejected");
  await assert.rejects(
    api.decide(
      run.run_id,
      b.case_id,
      { expected_case_version: 1, decision: "Approved" },
      api.newKey(),
    ),
    err("CASE_VERSION_CONFLICT"),
  );
  const pending = list.items.find((c) => c.status === "Pending");
  await assert.rejects(
    api.decide(
      run.run_id,
      pending.case_id,
      { expected_case_version: 1, decision: "Approved" },
      api.newKey(),
    ),
    err("INVALID_STATE"),
  );
  const upload = await api.uploadFiles(dataset.dataset_id, [
    new File(["x"], "CGlobal_NewContract.pdf", { type: "application/pdf" }),
    new File(["x"], "Ground_Truth.json"),
  ]);
  assert.equal(upload.accepted.length, 1);
  assert.equal(upload.excluded.length, 1);
  let j = await api.reevaluate(
    run.run_id,
    pending.case_id,
    { expected_case_version: 1, added_file_ids: [upload.accepted[0].file_id] },
    api.newKey(),
  );
  mock.simulateJobFailure(j.job_id);
  await wait(180);
  assert.equal((await api.getJob(j.job_id)).status, "Failed");
  assert.equal((await api.getCase(run.run_id, pending.case_id)).case_version, 1);
  j = await api.reevaluate(
    run.run_id,
    pending.case_id,
    { expected_case_version: 1, added_file_ids: [upload.accepted[0].file_id] },
    api.newKey(),
  );
  await wait(180);
  await api.getJob(j.job_id);
  c = await api.getCase(run.run_id, pending.case_id);
  assert.equal(c.case_version, 2);
  assert.equal(c.status, "Pending");
  assert.equal(c.adjustment_amount_krw, null);
  assert.equal(c.calculation.status, "Skipped");
  const req = await api.createRequest({
    run_id: run.run_id,
    case_id: c.case_id,
    expected_case_version: 2,
    required_items: ["계약서"],
    reason: "조건 확인",
  });
  await api.recordSent(req.request_id, { sent_at: new Date().toISOString(), note: "외부 발송" });
  assert.equal((await api.listRequests(dataset.dataset_id)).items[0].status, "Sent");
  assert.equal((await api.getLedgers(dataset.dataset_id, "sales", 1)).items.length, 50);
  assert.equal((await api.getLedgers(dataset.dataset_id, "sales", 2)).items.length, 50);
  const json = JSON.parse(await (await api.exportRun(run.run_id, "json")).text());
  assert.equal(json.pending.length, 1);
  assert.equal(json.pending[0].case_version, 2);
  assert.equal(json.requests.length, 1);
  assert.match(await (await api.exportRun(run.run_id, "csv")).text(), /거래합계/);
  const nextRun = await api.startRun(m.manifest_id, api.newKey());
  await wait(180);
  await api.getRun(nextRun.run_id);
  assert.equal((await api.getCase(nextRun.run_id, b.case_id)).case_version, 1);
  assert.equal((await api.getCase(nextRun.run_id, b.case_id)).human_decision, "Awaiting");
  vm.runInContext(fs.readFileSync(path.join(base, "tests/fixtures/mock-api.js"), "utf8"), ctx);
  assert.equal(
    (await ctx.window.ATECH_MOCK_API.request(`/runs/${run.run_id}/cases/${b.case_id}`))
      .case_version,
    2,
  );
  console.log(
    "PASS: mock contract, idempotency, failure/retry, filter/search, amounts, approval/rejection, busy/conflict, pending gate, uploads, failed/successful jobs, requests, pagination, export, run isolation, reload persistence",
  );
  const live = {
    window: {
      ATECH_CONFIG: {
        mode: "live",
        apiBaseUrl: "http://backend.local/api/v1",
        credentials: "same-origin",
        timeoutMs: 50,
      },
    },
    URL,
    URLSearchParams,
    FormData,
    Blob,
    AbortController,
    crypto: require("node:crypto").webcrypto,
    setTimeout,
    clearTimeout,
    location: { origin: "http://frontend.local" },
    fetch: async (url, opts) => {
      assert.equal(
        url,
        "http://backend.local/api/v1/runs/run%2F1/cases?status=Review&page=2&page_size=20",
      );
      return new Response(JSON.stringify({ items: [], total: 0, page: 2, page_size: 20 }), {
        status: 200,
      });
    },
  };
  vm.createContext(live);
  vm.runInContext(fs.readFileSync(path.join(base, "api.js"), "utf8"), live);
  await live.window.ATECH_API.listCases("run/1", { status: "Review", page: 2 });
  live.fetch = async (url, opts) => {
    assert.equal(url, "http://backend.local/api/v1/datasets/new/files");
    assert.equal(opts.method, "POST");
    assert.equal(opts.body.getAll("files")[0].name, "contract.pdf");
    assert.deepEqual(JSON.parse(opts.body.get("relative_paths")), ["contract.pdf"]);
    assert.equal(opts.headers["Content-Type"], undefined);
    return new Response(JSON.stringify({ accepted: [], excluded: [], errors: [] }));
  };
  await live.window.ATECH_API.uploadFiles("new", [new File(["pdf"], "contract.pdf")]);
  live.fetch = async () =>
    new Response(
      JSON.stringify({
        error: { code: "CASE_VERSION_CONFLICT", message: "바뀜", details: { latest_version: 2 } },
        trace_id: "test",
      }),
      { status: 409 },
    );
  await assert.rejects(
    live.window.ATECH_API.getCase("run1", "case1"),
    err("CASE_VERSION_CONFLICT"),
  );
  live.fetch = async () => {
    throw new TypeError("offline");
  };
  await assert.rejects(live.window.ATECH_API.getDataset("id"), err("NETWORK_ERROR"));
  assert.equal(
    live.window.ATECH_API.absoluteUrl("/api/v1/files/1/content"),
    "http://backend.local/api/v1/files/1/content",
  );
  assert.equal(live.window.ATECH_API.absoluteUrl("javascript:alert(1)"), null);
  console.log(
    "PASS: live URL encoding/query, error contract, network error, no mock fallback, file URL resolution",
  );
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
