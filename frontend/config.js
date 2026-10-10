// Change only this configuration when the agreed backend becomes available.
window.ATECH_CONFIG = Object.freeze({
  mode: "mock", // 'mock' | 'live'; live never falls back to mock
  apiBaseUrl: "/api/v1", // e.g. http://localhost:8000/api/v1
  datasetId: null, // Start empty; restore the user's uploaded dataset after refresh
  clientName: "A테크㈜",
  closingDate: "2026-12-31",
  credentials: "same-origin", // use 'include' only when backend cookie/CORS policy requires it
  timeoutMs: 15000,
  pollIntervalMs: 1000,
  mockLatencyMs: 100,
  mockRunDurationMs: 4000,
  mockJobDurationMs: 1800,
});
