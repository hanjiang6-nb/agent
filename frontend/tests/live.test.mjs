import test from "node:test";
import assert from "node:assert/strict";

// Uses the actual Docker Nginx server. No fabricated API, fixture or intercepted response.
const origin = process.env.WORKBENCH_URL || "http://127.0.0.1:18180";
test("actual frontend and contract are served", async () => {
  const home = await fetch(origin + "/");
  const html = await home.text();
  const assets = [...html.matchAll(/(?:src|href)="(\/assets\/[^\"]+)"/g)].map(
    (match) => match[1],
  );
  assert.ok(
    assets.some((path) => path.endsWith(".js")),
    "Vite JavaScript bundle",
  );
  assert.ok(
    assets.some((path) => path.endsWith(".css")),
    "Vite CSS bundle",
  );
  for (const path of ["/", ...assets, "/contracts/openapi.json"]) {
    const response = await fetch(origin + path);
    assert.equal(response.status, 200, path);
    if (path === "/") assert.match(await response.text(), /Agent Workbench/);
    if (path.endsWith(".json"))
      assert.equal((await response.json()).openapi, "3.1.0");
  }
});
test("obsolete plain JavaScript entrypoint is not deployed", async () => {
  assert.equal((await fetch(origin + "/app.js")).status, 404);
});
test("business data requires an authenticated session", async () => {
  const response = await fetch(origin + "/api/v1/runs");
  assert.equal(response.status, 401);
  const data = await response.json();
  assert.equal(data.error.code, "UNAUTHENTICATED");
  assert.ok(data.error.request_id);
  assert.equal(data.items, undefined);
});

test("frontend proxy reaches real backend database readiness", async () => {
  const response = await fetch(origin + "/api/v1/health");
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.equal(data.status, 'ok');
  assert.equal(data.version, '0.3.0');
  assert.equal(data.database, 'ok');
  assert.equal(data.worker_online, true);
});
test("unknown routes do not become successful HTML API responses", async () => {
  assert.equal((await fetch(origin + "/does-not-exist")).status, 404);
});
