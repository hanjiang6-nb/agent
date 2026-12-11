const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
let library;
try { library = require.resolve("playwright"); }
catch { library = path.join(path.dirname(process.execPath), "../node_modules/playwright"); }
const {chromium} = require(library);
const repo = path.resolve(__dirname, "../..");
const evidence = process.argv[2] === "before"
  ? path.join(repo, "backend/var/verification/assistant-home")
  : path.join(repo, "frontend/evidence/dot-assistant");
const origin = "http://127.0.0.1:18180";
const sizes = {desktop:{width:1440,height:1000},mobile:{width:390,height:844}};

function getCredential() {
  const setting = fs.readFileSync(path.join(repo,"backend/.env"),"utf8")
    .match(/^\s*EMPLOYEE_OPERATOR_TOKEN\s*=\s*(.+?)\s*$/m);
  assert(setting,"请配置本地操作员密钥");
  return setting[1].trim().replace(/^["']|["']$/g,"");
}

async function connect(page,token,before) {
  const input=page.getByLabel("本地管理密钥");
  await input.fill(token);
  await page.getByRole("button",{name:before?"连接后端":"连接助理",exact:true}).click();
  await input.waitFor({state:"hidden"});
}

async function captureBefore(browser,token){
  const result=[];
  for(const [device,viewport] of Object.entries(sizes)){
    const context=await browser.newContext({viewport,deviceScaleFactor:1});
    try{
      const page=await context.newPage();
      await page.goto(origin+"/#messages");
      await connect(page,token,true);
      const panel=page.locator(".source-view");
      await panel.waitFor();
      await panel.locator(".employee-message").first().waitFor({timeout:15000});
      await page.screenshot({path:path.join(evidence,"before-"+device+".png")});
      result.push({device,url:page.url(),viewport,messages:await panel.locator(".employee-message").count()});
    }finally{await context.close();}
  }
  return result;
}

const projectApi = "/api/v1/feishu/project";
const tidy = text => String(text || "").replace(/\s+/g, "");
function plainAnswer(text) {
  return tidy(text.split(/\r?\n/).map(line => line.trim()
    .replace(/^(?:#{1,6}|[-*+]|\d+[.)、])\s+/, "")
    .replace(/\*\*([^*\n]+)\*\*|`([^`\n]+)`/g, (_, bold, code) => bold || code)).join(""));
}

async function read(page, token, path) {
  const response = await page.request.get(origin + projectApi + path, {
    headers: {Authorization: "Bearer " + token},
  });
  assert(response.ok(), "项目接口读取失败 " + response.status());
  return response.json();
}

async function capture(page, name, device) {
  await page.screenshot({path: path.join(evidence, name + "-" + device + ".png"), animations: "disabled"});
}

async function measure(page, selectors) {
  const measurement = await page.evaluate(list => {
    const viewport = {width: innerWidth, height: innerHeight};
    const widths = [document.documentElement.scrollWidth, document.body.scrollWidth];
    const controls = list.map(selector => {
      const node = document.querySelector(selector);
      if (!node) throw Error("缺少可见区域 " + selector);
      const {left, right, top, bottom, width, height} = node.getBoundingClientRect();
      return {selector, left, right, top, bottom, width, height};
    });
    const main = document.querySelector(".a-main");
    const header = document.querySelector(".a-header").getBoundingClientRect();
    return {viewport, page_width: Math.max(...widths), controls,
      header_top: header.top, header_bottom: header.bottom, document_scroll: scrollY,
      visual_scroll: visualViewport?.pageTop, visual_height: visualViewport?.height,
      main_scroll: main.scrollTop, document_height: document.documentElement.scrollHeight,
    };
  }, selectors);
  assert(measurement.page_width <= measurement.viewport.width + 1, "页面水平溢出 " + JSON.stringify(measurement));
  assert(Math.abs(measurement.header_top) <= 1 && Math.abs(measurement.document_scroll) <= 1 &&
    measurement.document_height <= measurement.viewport.height + 1,
    "外层页面发生额外竖向滚动，顶部导航可能被裁切 " + JSON.stringify(measurement));
  for (const c of measurement.controls) {
    assert(c.left >= -1 && c.right <= measurement.viewport.width + 1 && c.width > 0 && c.height > 0,
      "控件水平裁切 " + JSON.stringify(c));
    assert(c.top >= -1 && c.bottom <= measurement.viewport.height + 1, "控件垂直裁切 " + JSON.stringify(c));
  }
  return measurement;
}

async function openNavigation(page) {
  await page.getByRole("button", {name: "最近对话", exact: true}).click();
  await page.getByTestId("recent-session").first().waitFor();
}

async function verifyViewport(browser, token, device, viewport) {
  const mobile = device === "mobile";
  const context = await browser.newContext({viewport, deviceScaleFactor: 1, isMobile: mobile, hasTouch: mobile});
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const errors = [], unexpectedWrites = [], reminderOpens = [];
  page.on("pageerror", error => errors.push(error.message));
  let selectedAlert;
  await context.route("**/api/**", async route => {
    const req = route.request();
    if (["GET", "HEAD"].includes(req.method())) return route.continue();
    const pathname = new URL(req.url()).pathname;
    if (req.method() === "POST" && pathname === projectApi + "/questions" && selectedAlert) {
      const body = req.postDataJSON();
      if (body.alert_id === selectedAlert.attention_id && body.chat_id === selectedAlert.project_chat_id &&
          body.evidence_version === selectedAlert.evidence_version) {
        reminderOpens.push({alert_id: body.alert_id, evidence_version: body.evidence_version});
        return route.continue();
      }
    }
    unexpectedWrites.push({method: req.method(), pathname});
    return route.abort();
  });
  try {
    const entry = mobile ? "/#messages" : "/";
    await page.goto(origin + entry);
    await page.getByTestId("assistant-home").waitFor();
    await connect(page, token, false);
    await page.getByRole("heading", {name: "今天想先聊什么？"}).waitFor();
    const cards = page.getByTestId("attention-item");
    await cards.first().waitFor();
    const title = await cards.first().locator("strong").innerText();
    const attention = await read(page, token, "/attention");
    selectedAlert = attention.items.find(item => item.title === title);
    assert(selectedAlert, "首页提醒没有对应的真实项目事项");
    const input = page.getByRole("textbox", {name: "你的问题"});
    const submit = page.getByRole("button", {name: "发送问题"});
    const controls = ["#assistant-question", "button[aria-label='发送问题']"];
    const home = await measure(page, controls);
    await capture(page, "after", device);

    await openNavigation(page);
    const buttons = page.getByTestId("recent-session");
    await buttons.first().waitFor();
    const byTitle = await buttons.locator("span").allInnerTexts();
    const recent = await read(page, token, "/questions?chat_id=" + encodeURIComponent(selectedAlert.project_chat_id));
    assert(byTitle.length > 0 && byTitle.every(x => recent.some(s => (s.title || "项目对话") === x)),
      "近期列表有非当前项目会话标题");
    if (mobile) {
      await measure(page, ["[data-testid='recent-session']"]);
      await capture(page, "sidebar", device);
    }
    // 直接从真实详情中挑选有完整回答与引文的会话，同名会话依次匹配。
    let history, turn, historyButton;
    for (const session of recent.filter(s => s.title && byTitle.includes(s.title))) {
      const detail = await read(page, token, "/questions/" + session.id);
      const proven = detail.turns.findLast(t => t.answer?.answer && t.answer?.citations?.some(c => c.quote));
      if (proven) {
        const siblings = recent.filter(s => s.title === session.title);
        const offset = siblings.findIndex(s => s.id === session.id);
        const positions = byTitle.flatMap((value, index) => value === session.title ? [index] : []);
        historyButton = buttons.nth(positions[offset]);
        history = detail;
        turn = proven;
        break;
      }
    }
    assert(history, "近期会话中找不到已有回答和引用的真实回合");
    await historyButton.click();
    await page.waitForURL(u => new URLSearchParams(u.hash.split("?")[1]).get("session") === history.id);
    const article = page.getByTestId("question-turn").nth(history.turns.findIndex(t => t.sequence === turn.sequence));
    const answer = article.getByTestId("answer-content");
    await answer.waitFor();
    assert.equal(tidy(await answer.textContent()), plainAnswer(turn.answer.answer), "网页回答和已保存的模型原文不一致");
    const sourceDetails = article.locator("details").filter({has: page.locator("summary", {hasText: "查看依据"})});
    await sourceDetails.locator("summary").click();
    const quotes = await sourceDetails.locator("blockquote").allTextContents();
    assert.deepEqual(quotes.map(tidy), turn.answer.citations.map(c => tidy((c.label || "") + (c.quote || ""))),
      "网页已展开的引文与真实回答依据不一致");
    await sourceDetails.locator("summary").scrollIntoViewIfNeeded();
    const historyLayout = await measure(page, controls);
    await capture(page, "history", device);

    // 长标题曾撑宽整个手机会话，即使今天最新一条问题很短，仍直接覆盖该边界。
    const longest = recent.filter(s => s.title && byTitle.includes(s.title))
      .sort((a, b) => b.title.length - a.title.length)[0];
    await openNavigation(page);
    await buttons.nth(byTitle.indexOf(longest.title)).click();
    await page.waitForURL(u => new URLSearchParams(u.hash.split("?")[1]).get("session") === longest.id);
    await page.getByTestId("answer-content").last().waitFor();
    const longRefs = page.getByTestId("question-turn").locator("details").last();
    if (await longRefs.count()) {
      if (await longRefs.getAttribute("open") === null) await longRefs.locator("summary").click();
      await longRefs.locator("summary").scrollIntoViewIfNeeded();
    }
    const longLayout = await measure(page, controls);
    await capture(page, "long-history", device);

    await openNavigation(page);
    await page.getByRole("dialog").getByRole("button", {name: "新对话", exact: true}).click();
    await page.getByRole("heading", {name: "今天想先聊什么？"}).waitFor();
    assert.equal(await page.getByTestId("question-turn").count(), 0);
    assert.equal(await input.inputValue(), "");
    assert.equal(await submit.isEnabled(), false);
    await input.fill("这个项目有哪些已经核实的进展？");
    assert.equal(await submit.isEnabled(), true);
    await input.fill("");
    await cards.filter({hasText: selectedAlert.title}).first().click();
    const alertBox = page.getByTestId("alert-context");
    await alertBox.getByRole("heading", {name: selectedAlert.title, exact: true}).waitFor();
    const alertSession = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("session");
    const detail = await read(page, token, "/questions/" + alertSession);
    assert.equal(detail.chat_id, selectedAlert.project_chat_id);
    assert.equal(detail.alert_context.alert_id, selectedAlert.attention_id);
    assert.equal(detail.alert_context.evidence_revision, selectedAlert.evidence_version);
    const alertRefs = alertBox.locator("details");
    await alertRefs.locator("summary").click();
    const alertQuotes = await alertRefs.locator("blockquote").allTextContents();
    assert.equal(alertQuotes.length, detail.alert_context.sources.length);
    assert(alertQuotes.length > 0);
    for (const [index, source] of detail.alert_context.sources.entries()) {
      const content = source.quote || (source.source === "task" ? "表中此栏为空" : "原文暂不可用");
      assert.equal(tidy(alertQuotes[index]), tidy((source.label || "") + content), "提醒引文不一致");
    }
    await alertBox.getByRole("heading").scrollIntoViewIfNeeded();
    const reminderLayout = await measure(page, controls);
    await capture(page, "reminder", device);

    await openNavigation(page);
    await page.getByRole("dialog").getByRole("button", {name: "项目工作台", exact: true}).click();
    await page.waitForURL(u => u.hash === "#overview");
    await page.locator("summary[aria-label='更多项目功能']").click();
    await page.getByRole("button", {name: "消息与同步", exact: true}).click();
    await page.waitForURL(u => u.hash === "#sync");
    const messages = page.locator(".source-view .employee-message");
    await messages.first().waitFor();
    const rawCount = await messages.count();
    await capture(page, "sync", device);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpectedWrites, []);
    assert.equal(reminderOpens.length, 1);
    return {device, viewport, entry, authenticated: true, layout: home, recent_titles: byTitle,
      history: {session: history.id, round: turn.sequence, question: turn.question,
        displayed_answer_matches_api: true, displayed_references: quotes.length, layout: historyLayout},
      longest_history: {session: longest.id, title: longest.title, layout: longLayout},
      reminder: {session: alertSession, title, evidence_version: selectedAlert.evidence_version,
        displayed_references: alertQuotes.length, layout: reminderLayout}, draft_can_send: true, admin_sync_messages: rawCount,
      external_sends: 0, unexpected_writes: unexpectedWrites, allowed_reminder_opens: reminderOpens, page_errors: errors};
  } catch (error) {
    if (!await page.locator("input[type=password]").isVisible()) await capture(page, "failed", device);
    fs.writeFileSync(path.join(evidence, "failed-" + device + ".json"),
      JSON.stringify({checked_at: new Date().toISOString(), device, viewport,
        url: page.url(), error: error.message, browser_errors: errors}, null, 2));
    throw error;
  } finally {
    await context.close();
  }
}

async function main(){
  const phase=process.argv[2];
  assert(["before", "after"].includes(phase), "请指定 before 或 after 阶段");
  fs.mkdirSync(evidence,{recursive:true});
  const token=getCredential();
  const browser=await chromium.launch({channel:"msedge",headless:true});
  try{
    const results = [];
    if (phase === "before") results.push(...await captureBefore(browser,token));
    else {
      for (const [device, viewport] of Object.entries(sizes))
        results.push(await verifyViewport(browser, token, device, viewport));
    }
    const report={checked_at:new Date().toISOString(),browser:browser.version(),results};
    fs.writeFileSync(path.join(evidence,phase+".json"),JSON.stringify(report,null,2));
    console.log(JSON.stringify(report));
  }finally{await browser.close();}
}
main().catch(error=>{console.error(error.message);process.exitCode=1;});
