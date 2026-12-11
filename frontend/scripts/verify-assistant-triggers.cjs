// Read-only end-to-end check of the deployed assistant against its actual project API.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
let playwright;
try { playwright = require("playwright"); }
catch { playwright = require(path.resolve(path.dirname(process.execPath), "../node_modules/playwright")); }

async function main() {
  const backend = path.resolve(__dirname, "../../backend");
  const directory = path.join(backend, "var/verification/assistant-tools");
  const token = fs.readFileSync(path.join(backend, ".env"), "utf8")
    .match(/^\s*EMPLOYEE_OPERATOR_TOKEN\s*=\s*(.+?)\s*$/m)[1].trim().replace(/^["']|["']$/g, "");
  const browser = await playwright.chromium.launch({channel: "msedge", headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1120, height: 870}});
    const errors = [], writes = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", req => { if (!["GET", "HEAD"].includes(req.method())) writes.push(req.method()); });
    const origin = "http://127.0.0.1:18180";
    await page.goto(origin + "/#messages");
    const endpoint = origin + "/api/v1/feishu/project/attention";
    const anon = await page.request.get(endpoint);
    assert.equal(anon.status(), 401);
    await page.getByLabel("本地管理密钥").fill(token);
    await page.getByRole("button", {name:"连接助理", exact: true}).click();
    const explanation = page.locator(".a-rules");
    await explanation.locator("summary").click();
    const response = await page.request.get(endpoint, {headers:{Authorization:"Bearer " + token}});
    assert.equal(response.status(), 200);
    const data = await response.json();
    const text = await explanation.innerText();
    for (const rule of data.trigger_rules) assert(text.includes(rule.description), rule.name);
    const project = Object.entries(data.deadline_coverage).find(([, v]) =>
      v.current && text.includes(v.open_tasks + " 项未关闭任务，其中 " + v.with_deadline + " 项填写了截止日期"));
    assert(project, "页面与表格的截止日期覆盖情况不一致");
    const eligible = data.subscriptions.filter(s => s.project_chat_id === project[0] && s.enabled && s.can_enable);
    for (const sub of eligible) assert(text.includes(sub.name));
    assert.deepEqual(errors, []); assert.deepEqual(writes, []);
    fs.mkdirSync(directory, {recursive:true});
    await explanation.scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(directory, "trigger-rules.png")});
    const result = {checked_at:new Date().toISOString(), anonymous_http:anon.status(), authenticated_http:response.status(),
      rules:data.trigger_rules, project:project[1], eligible_recipients:eligible.length,
      link:"http://127.0.0.1:18180/#messages", text, errors, writes};
    fs.writeFileSync(path.join(directory, "trigger-rules.json"), JSON.stringify(result, null, 2));
    console.log(JSON.stringify({project:project[1], eligible_recipients:eligible.length, rules:data.trigger_rules.length, writes}));
  } finally { await browser.close(); }
}
main().catch(err => { console.error(err.message); process.exitCode=1; });
