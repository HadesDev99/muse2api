/**
 * Run: node tests/test_admin_api_error_messages.mjs
 *
 * Behavioral test for web/src/lib/api.ts (createApiClient):
 * non-JSON error responses must surface a clear HTTP-status hint (never raw HTML),
 * JSON detail/message/error handling and success passthrough stay accurate,
 * and stale 401 responses cannot sign out a newer API key.
 */
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const apiPath = join(here, "..", "web", "src", "lib", "api.ts");
const { createApiClient } = await import(apiPath);

function makeApi({ status, text, lang = "vi" }, onAuthChange = () => {}) {
  return createApiClient({
    getKey: () => "test-key",
    getLang: () => lang,
    onAuthChange,
    fetchImpl: async () => ({
      status,
      ok: status >= 200 && status < 300,
      text: async () => text,
    }),
  });
}

const run = async (name, fn) => {
  await fn();
  console.log("PASS", name);
};

const cloudflareHtml =
  "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body>" +
  "<center>cloudflare</center> lots of markup ... aa</body></html>";

await run("502 Cloudflare HTML in EN -> neutral hint, no HTML leak, no nginx claim", async () => {
  const api = makeApi({ status: 502, text: cloudflareHtml, lang: "en" });
  await assert.rejects(() => api("/admin/accounts/1/quota", { method: "POST" }), (e) => {
    assert.match(e.message, /Bad gateway error \(HTTP 502\)/);
    assert.ok(!e.message.includes("<"), "must not leak HTML source");
    assert.ok(!/Nginx|nginx/i.test(e.message), "must not hard-code Nginx");
    return true;
  });
});

await run("502 nginx HTML in VI -> clean VI hint, no timeout claim", async () => {
  const api = makeApi({ status: 502, text: "<html><h1>502 Bad Gateway</h1></html>", lang: "vi" });
  await assert.rejects(() => api("/admin/accounts"), (e) => {
    assert.match(e.message, /HTTP 502/);
    assert.ok(!/timeout|quá thời gian/i.test(e.message));
    return true;
  });
});

for (const [status, snippet] of [
  [503, "Service temporarily unavailable"],
  [504, "Gateway timeout"],
  [500, "Internal server error"],
  [429, "Too many requests"],
]) {
  await run(`${status} non-JSON -> EN status hint`, async () => {
    const api = makeApi({ status, text: "<html></html>", lang: "en" });
    await assert.rejects(() => api("/admin/accounts"), (e) => {
      assert.ok(e.message.includes(snippet));
      assert.ok(e.message.includes(`HTTP ${status}`));
      return true;
    });
  });
}

await run("JSON detail translated in VI and preserved cleanly in EN", async () => {
  const apiEn = makeApi({ status: 409, text: '{"detail":"Quota check failed: session expired"}', lang: "en" });
  await assert.rejects(() => apiEn("/admin/accounts/1/quota"), (e) => {
    assert.equal(e.message, "Quota check failed: session expired");
    return true;
  });
  const apiVi = makeApi({ status: 409, text: '{"detail":"Quota check failed: session expired"}', lang: "vi" });
  await assert.rejects(() => apiVi("/admin/accounts/1/quota"), (e) => {
    assert.equal(e.message, "Lỗi kiểm tra hạn mức: session expired");
    return true;
  });
});

await run("JSON error.message and error object still handled", async () => {
  const api1 = makeApi({ status: 400, text: '{"message":"m2a_key required"}', lang: "en" });
  await assert.rejects(() => api1("/x"), (e) => e.message === "m2a_key required");
  const api2 = makeApi({ status: 400, text: '{"error":{"message":"bad input"}}', lang: "en" });
  await assert.rejects(() => api2("/x"), (e) => e.message === "bad input");
});

await run("401 branch returns localized auth message", async () => {
  const apiVi = makeApi({ status: 401, text: '{"detail":"Unauthorized"}', lang: "vi" });
  await assert.rejects(() => apiVi("/admin/accounts"), (e) => e.message === "API Key chưa nhập hoặc không đúng");
  const apiEn = makeApi({ status: 401, text: '{"detail":"Unauthorized"}', lang: "en" });
  await assert.rejects(() => apiEn("/admin/accounts"), (e) => e.message === "API Key is missing or invalid");
});

await run("401 on /admin/auth/login preserves localized password error", async () => {
  const apiVi = makeApi({ status: 401, text: '{"detail":"Invalid password"}', lang: "vi" });
  await assert.rejects(() => apiVi("/admin/auth/login", { method: "POST" }), (e) => e.message === "Sai mật khẩu");
  const apiEn = makeApi({ status: 401, text: '{"detail":"Invalid password"}', lang: "en" });
  await assert.rejects(() => apiEn("/admin/auth/login", { method: "POST" }), (e) => e.message === "Invalid password");
});

await run("success response passthrough unchanged", async () => {
  const payload = JSON.stringify({ ok: true, quota: 42 });
  const api = makeApi({ status: 200, text: payload });
  const data = await api("/admin/accounts/1/quota", { method: "POST" });
  assert.equal(JSON.stringify(data), payload);
});

await run("only authenticated checks can change login state", async () => {
  const states = [];
  const respond = (status, text = "{}") => makeApi({ status, text }, (ok) => states.push(ok));
  await respond(200)("/admin/update/check?force=true");
  await assert.rejects(respond(502, cloudflareHtml)("/admin/status"));
  await assert.rejects(respond(401)("/admin/accounts/1/quota"));
  assert.deepEqual(states, []);
  await assert.rejects(respond(401)("/admin/status"));
  await respond(200)("/admin/accounts");
  assert.deepEqual(states, [false, true]);
});

await run("a delayed 401 for a previous key cannot sign out the new key", async () => {
  let currentKey = "old";
  const api = createApiClient({
    getKey: () => currentKey,
    getLang: () => "vi",
    onAuthChange: () => assert.fail("stale request changed authentication state"),
    fetchImpl: async () => ({ status: 401, ok: false, text: async () => "{}" }),
  });
  const pending = api("/admin/status");
  currentKey = "new";
  await assert.rejects(pending, /API Key/);
});

console.log("ALL PASS");
