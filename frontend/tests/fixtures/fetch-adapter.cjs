// Test-only HTTP fixture. Production api.js always uses fetch.
module.exports = (context) => {
  context.fetch = async (url, init) => {
    const target = new URL(url, context.location.origin);
    const body =
      init.body instanceof FormData ? init.body : init.body ? JSON.parse(init.body) : undefined;
    try {
      const value = await context.window.ATECH_MOCK_API.request(
        target.pathname.replace(/^\/api\/v1/, "") + target.search,
        { method: init.method, body, idempotencyKey: init.headers["Idempotency-Key"] },
      );
      return { ok: true, status: 200, json: async () => value, blob: async () => value };
    } catch (error) {
      return { ok: false, status: error.status || 500, json: async () => error.payload };
    }
  };
};
