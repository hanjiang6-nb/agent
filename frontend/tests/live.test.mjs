import test from "node:test";
import assert from "node:assert/strict";
import { reminderDeliveryText, reminderSubscriptionText } from "../src/employee-display.js";

// Uses the actual Docker Nginx server. No fabricated API, fixture or intercepted response.
const origin = process.env.WORKBENCH_URL || "http://127.0.0.1:18180";
const backend = process.env.BACKEND_URL || "http://127.0.0.1:18081";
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
    if (path === "/") assert.match(await response.text(), /<title>飞书项目助理 · 数字员工<\/title>/);
    if (path.endsWith(".json"))
      assert.equal((await response.json()).openapi, "3.1.0");
  }
});
test("obsolete plain JavaScript entrypoint is not deployed", async () => {
  assert.equal((await fetch(origin + "/app.js")).status, 404);
});
test("business data requires an authenticated session", async () => {
  for (const path of ["/api/v1/feishu/messages", "/api/v1/feishu/project/attention"]) {
    const response = await fetch(origin + path);
    assert.equal(response.status, 401, path);
    assert.equal(response.headers.get("WWW-Authenticate"), "Bearer");
    const data = await response.json();
    assert.deepEqual(Object.keys(data), ["detail"]);
  }
});

test("backend readiness checks a real database connection", async () => {
  const response = await fetch(backend + "/readyz");
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.equal(data.status, "ready");
  assert.ok(data.database.database_name);
  assert.ok(data.database.database_user);
});
test("unknown routes do not become successful HTML API responses", async () => {
  assert.equal((await fetch(origin + "/does-not-exist")).status, 404);
});

test("delivery copy separates preparing, sending, receipt checks and cancellation", () => {
  for (const [display_state, text] of Object.entries({
    ready: "等待投递",
    preparing: "发送前核验中",
    sending: "已进入发送阶段，等待飞书确认",
    verifying: "正在核对飞书回执",
    needs_confirmation: "投递结果待核实",
    held_unsubscribed: "当前未订阅，暂停投递",
    cancelled_unsubscribed: "订阅已关闭，本次未发送",
    succeeded: "飞书已核验送达",
  })) {
    assert.equal(reminderDeliveryText({ display_state }), text);
  }
  assert.equal(reminderDeliveryText({ state: "superseded" }), "原投递计划已取消");
});

test("stale member verification and paused delivery stay visible", () => {
  assert.equal(reminderSubscriptionText({availability: "available", can_enable: true, enabled: false}),
    "私聊已激活 · 未订阅");
  assert.equal(reminderSubscriptionText({availability: "verification_pending", can_enable: false, enabled: true}),
    "等待重新核验项目成员身份 · 已订阅，暂停投递");
});
