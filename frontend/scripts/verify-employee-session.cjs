// 真实本机 Edge，只读取现有问答和订阅。参数为问答会话 ID，可追加 --all-items 核对事项覆盖。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
let browserLibrary;
try {
  browserLibrary = require.resolve("playwright");
} catch {
  browserLibrary = path.resolve(path.dirname(process.execPath), "../node_modules/playwright");
}
const { chromium } = require(browserLibrary);
const repo = path.resolve(__dirname, "../..");
const origin = "http://127.0.0.1:18180";
const evidenceDir = path.join(repo, "backend/var/verification/attention-assistant");

async function verify() {
  const id = process.argv[2];
  assert.match(id || "", /^[0-9a-f-]{36}$/i, "请提供一个已有的工作台问答会话 ID");
  const credential = fs.readFileSync(path.join(repo, "backend/.env"), "utf8")
    .match(/^\s*EMPLOYEE_OPERATOR_TOKEN\s*=\s*(.+?)\s*$/m);
  assert(credential, "本地配置缺少 EMPLOYEE_OPERATOR_TOKEN");
  const token = credential[1].trim().replace(/^["']|["']$/g, "");
  const browser = await chromium.launch({channel: "msedge", headless: true});
  try {
    const page = await browser.newPage({ viewport: { width: 1360, height: 1000 } });
    const errors = [], writes = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", req => {
      if (!["GET", "HEAD"].includes(req.method())) writes.push(new URL(req.url()).pathname);
    });
    async function read(endpoint) {
      const r = await page.request.get(origin + "/api/v1/feishu/project" + endpoint,
        { headers: { Authorization: "Bearer " + token } });
      assert(r.ok(), `读取失败（${r.status()}）`);
      return r.json();
    }
    const [attention, session] = await Promise.all([read("/attention"), read("/questions/" + id)]);
    const roundArg = process.argv.find(value => value.startsWith("--turn="));
    const turn = roundArg
      ? session.turns.find(item => item.sequence === Number(roundArg.slice(7)))
      : session.turns.at(-1);
    assert(turn?.answer?.answer, "选定轮次尚无已完成的回答");
    const artifact = `session-${id}-turn-${turn.sequence}`;
    fs.mkdirSync(evidenceDir, { recursive: true });
    await page.goto(origin + "/employee.html#overview");
    await page.getByLabel("本地管理密钥").fill(token);
    await page.getByRole("button", { name: "连接助理", exact: true }).click();
    const panel = page.getByRole("region", { name: "需要关注" });
    await panel.locator(".subscriptions summary").click();
    const ledger = await Promise.all(attention.subscriptions.map(async (sub, index) => {
      const row = panel.locator(".subscription").nth(index);
      const text = await row.innerText();
      assert.equal(typeof sub.can_enable, "boolean");
      assert(text.includes(sub.name));
      assert.equal(await row.getByRole("button").isEnabled(), sub.enabled || sub.can_enable);
      return { availability: sub.availability, can_enable: sub.can_enable, enabled: sub.enabled, text };
    }));
    await panel.locator(".subscriptions").screenshot({path: path.join(evidenceDir, "live-subscriptions.png")});
    await page.goto(origin + "/employee.html#context?" + new URLSearchParams({chat: session.chat_id, session: id}));
    const article = page.locator(".question-turn").filter({
      has: page.locator(".question-user small", {hasText: "第 " + turn.sequence + " 轮"}),
    });
    await article.waitFor();
    const answer = (await article.locator(".question-answer p").first().innerText()).trim();
    assert.equal(answer, turn.answer.answer.trim());
    const citations = article.locator(".question-answer details");
    if (await citations.count()) await citations.locator("summary").click();
    const coverage = attention.items.filter(i => i.project_chat_id === session.chat_id).map(i => ({
      title: i.title,
      mentioned: answer.includes(i.title) || Boolean(i.task_code && answer.includes(i.task_code)),
    }));
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);
    const evidence = (await citations.locator("blockquote").allTextContents()).map(quote => quote.trim());
    assert.deepEqual(evidence, (turn.answer.citations || []).map(cite => cite.quote.trim()));
    const result = {
      verified_at: new Date().toISOString(), session: id, question: turn.question,
      answer, evidence,
      coverage, subscriptions: ledger, completed_turn: turn.sequence, browser_errors: errors, writes,
    };
    if (process.argv.includes("--all-items")) {
      assert(coverage.length > 0 && coverage.every(item => item.mentioned), "回答未提及本群的每项关注事项");
    }
    await article.screenshot({path: path.join(evidenceDir, artifact + ".png")});
    fs.writeFileSync(path.join(evidenceDir, artifact + ".json"), JSON.stringify(result, null, 2));
    console.log(JSON.stringify({ session: id, round: turn.sequence, coverage, subscriptions: ledger.length, writes: writes.length }));
  } finally {
    await browser.close();
  }
}
verify().catch(error => { console.error(error.message); process.exitCode = 1; });
