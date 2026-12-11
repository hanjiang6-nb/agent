<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import Icon from "./Icon.vue";
import AssistantMark from "./AssistantMark.vue";
import TaskReminderReceipt from "./TaskReminderReceipt.vue";
import AssistantAnswer from "./AssistantAnswer.vue";

const props = defineProps({
  token: { type: String, default: "" }, target: { type: Object, default: () => ({}) },
  connecting: Boolean, loginError: { type: String, default: "" },
  destinationLabel: { type: String, default: "" },
});
const emit = defineEmits(["connect", "logout", "navigate", "open-question"]);
const directory = inject("employeeDirectory", ref({ chats: {} }));
const secret = ref(""), draft = ref(""), menuOpen = ref(false), expanded = ref(false);
const items = ref([]), sessions = ref([]), detail = ref(null), allowed = ref([]);
const triggerSettings = ref(null);
const attentionError = ref(""), historyError = ref(""), detailError = ref(""), actionError = ref("");
const historyLoading = ref(false), detailLoading = ref(false), action = ref("");
const feedLoading = ref(false), projectsLoaded = ref(false);
const page = ref(null), input = ref(null), menuButton = ref(null), drawer = ref(null);
const groupNames = computed(() => directory.value?.chats || {});
const groups = computed(() => [...new Set([
  ...Object.keys(groupNames.value), ...allowed.value,
  ...items.value.map(item => item.project_chat_id),
])]);
const chat = computed(() => props.target?.chat || groups.value[0] || "");
const selected = computed(() => props.target?.session || "");
const groupItems = computed(() => items.value.filter(i => i.project_chat_id === chat.value));
const clockCoverage = computed(() => triggerSettings.value?.deadline_coverage?.[chat.value]);
const recipientNames = computed(() => (triggerSettings.value?.subscriptions || [])
  .filter(s => s.project_chat_id === chat.value && s.enabled && s.can_enable).map(s => s.name));
const shownItems = computed(() => expanded.value ? groupItems.value : groupItems.value.slice(0, 3));
const recent = computed(() => sessions.value.filter(s => s.revision > 0 || s.title));
const pending = computed(() => detail.value?.turns.some(t => ["pending", "running"].includes(t.status) || t.retry?.after));
const title = computed(() => detail.value?.alert_context?.title || detail.value?.turns[0]?.question ||
  sessions.value.find(s => s.id === selected.value)?.title || "新对话");
const kinds = { risk_review: "风险待复核", evidence_needed: "等待补证", coordination_blocker: "协作受阻",
  deadline_approaching: "截止前提醒", deadline_due: "截止节点提醒", deadline_overdue: "逾期跟进" };
function sourceText(item) {
  const sourceNames = {task: "任务表", message: "群消息"};
  return [...new Set((item.evidence || []).map(entry => sourceNames[entry.source]).filter(Boolean))].join("、");
}
const readyToSend = computed(() => Boolean(props.token && chat.value && draft.value.trim() && !pending.value &&
  !action.value && (!selected.value || detail.value)));
const groupName = id => groupNames.value[id] || "项目群";
const dateText = value => value ? new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "numeric", day: "numeric",
}).format(new Date(value)) : "";
let alive = true, authEpoch = 0, listSeq = 0, detailSeq = 0, feedSeq = 0;
let timer, ticks = 0, submission = null;
const drafts = new Map();
const draftKey = (group, session) => group + "/" + (session || "");
function active(epoch) { return alive && epoch === authEpoch && Boolean(props.token); }
async function request(path, body, external = false) {
  const key = props.token;
  const response = await fetch((external ? "/api/v1/feishu" : "/api/v1/feishu/project") + path, {
    method: body === undefined ? "GET" : "POST", cache: "no-store", signal: AbortSignal.timeout(30000),
    headers: {Authorization: "Bearer " + key, ...(body === undefined ? {} : {"Content-Type": "application/json"})},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && key && props.token === key && alive) emit("logout");
    const problem = value.detail || value.error;
    const error = new Error(typeof problem === "string" ? problem : problem?.message || "请求失败，请重试。");
    error.code = problem?.code;
    error.status = response.status;
    throw error;
  }
  return value;
}
function errorText(error) {
  return error.name === "TimeoutError" || error.name === "AbortError" ? "连接超时，请重试。" : error.message;
}
async function readAttention() {
  const epoch = authEpoch, seq = ++feedSeq;
  feedLoading.value = true;
  try {
    const data = await request("/attention");
    if (!active(epoch) || seq !== feedSeq) return;
    items.value = data.items; triggerSettings.value = data; attentionError.value = "";
  } catch (err) {
    if (active(epoch) && seq === feedSeq) attentionError.value = errorText(err);
  } finally { if (seq === feedSeq) feedLoading.value = false; }
}
async function readHistory(group = chat.value) {
  const epoch = authEpoch, seq = ++listSeq;
  if (!group || !props.token) return;
  historyLoading.value = true;
  try {
    const data = await request("/questions?chat_id=" + encodeURIComponent(group));
    if (!active(epoch) || seq !== listSeq || group !== chat.value) return;
    sessions.value = data; historyError.value = "";
  } catch (err) {
    if (active(epoch) && seq === listSeq) historyError.value = errorText(err);
  } finally { if (seq === listSeq) historyLoading.value = false; }
}
async function readDetail(id = selected.value) {
  const epoch = authEpoch, seq = ++detailSeq;
  if (!id || !props.token) return;
  detailLoading.value = true;
  try {
    const data = await request("/questions/" + encodeURIComponent(id));
    if (!active(epoch) || seq !== detailSeq || id !== selected.value) return;
    if (data.chat_id !== chat.value) throw new Error("这段对话属于另一个项目群。");
    const previous = detail.value;
    const scroller = page.value;
    const following = scroller && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 30 &&
      !scroller.querySelector('details[open]');
    const changed = previous && (previous.turns.length !== data.turns.length ||
      previous.turns.at(-1)?.status !== data.turns.at(-1)?.status);
    detail.value = data; detailError.value = "";
    await nextTick();
    if (!active(epoch) || seq !== detailSeq || !scroller) return;
    if (!previous && data.turns.length && !data.alert_context) {
      const last = scroller.querySelector(".a-turn:last-child");
      if (last) scroller.scrollTop += last.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 18;
    } else if (following && changed) scroller.scrollTop = scroller.scrollHeight;
  } catch (err) {
    if (active(epoch) && seq === detailSeq) detailError.value = errorText(err);
  } finally { if (seq === detailSeq) detailLoading.value = false; }
}
function connect() {
  if (!secret.value.trim() || props.connecting) return;
  emit("connect", secret.value.trim());
}
function go(group, id = "") {
  menuOpen.value = false;
  emit("open-question", {chat: group, session: id});
}
function startNew() {
  if (action.value) return;
  if (!selected.value) { draft.value = ""; submission = null; actionError.value = ""; }
  go(chat.value);
  nextTick(() => input.value?.focus());
}
function workspace() { menuOpen.value = false; emit("navigate", "overview"); }
async function openItem(item) {
  if (action.value) return;
  const epoch = authEpoch, prior = selected.value;
  action.value = "reminder"; actionError.value = "";
  try {
    const data = await request("/questions", {chat_id: item.project_chat_id, alert_id: item.attention_id,
      evidence_version: item.evidence_version});
    if (active(epoch) && prior === selected.value && chat.value === item.project_chat_id) {
      go(data.chat_id, data.id); readHistory();
    }
  } catch (err) {
    if (active(epoch)) { actionError.value = errorText(err); readAttention(); }
  } finally { if (active(epoch)) action.value = ""; }
}
async function send() {
  if (!readyToSend.value) return;
  const epoch = authEpoch, group = chat.value, original = selected.value, text = draft.value.trim();
  const same = submission && submission.chat === group && submission.text === text &&
    [submission.original, submission.id].includes(original);
  if (!same) submission = {chat: group, original, id: original, text,
    createId: crypto.randomUUID(), requestId: crypto.randomUUID(), revision: detail.value?.revision || 0};
  const attempt = submission;
  action.value = "send"; actionError.value = "";
  try {
    if (!attempt.id) {
      const created = await request("/questions", {chat_id: group, client_request_id: attempt.createId});
      if (!active(epoch)) return;
      attempt.id = created.id; attempt.revision = created.revision;
    }
    const body = {question: text, request_id: attempt.requestId, expected_revision: attempt.revision};
    await request("/questions/" + encodeURIComponent(attempt.id) + "/turns", body);
    if (!active(epoch)) return;
    drafts.delete(draftKey(group, original)); drafts.delete(draftKey(group, attempt.id));
    if (chat.value === group && [original, attempt.id].includes(selected.value)) {
      draft.value = "";
      if (selected.value !== attempt.id) go(group, attempt.id);
      else await readDetail(attempt.id);
    }
    submission = null;
    if (chat.value === group) readHistory();
  } catch (err) {
    if (active(epoch) && group === chat.value && original === selected.value) {
      actionError.value = errorText(err);
      if (attempt.id && !original) { drafts.set(draftKey(group, attempt.id), text); go(group, attempt.id); }
      else if (selected.value) readDetail();
      if (err.status === 409) submission = null;
    }
  } finally { if (active(epoch)) action.value = ""; }
}
async function retryTurn(turn) {
  if (pending.value || action.value) return;
  const epoch = authEpoch, id = selected.value;
  action.value = "retry"; actionError.value = "";
  try {
    await request("/questions/" + encodeURIComponent(id) + "/turns/" + encodeURIComponent(turn.request_id) + "/retry", {});
    if (active(epoch) && selected.value === id) await readDetail(id);
  } catch (err) { if (active(epoch)) actionError.value = errorText(err); }
  finally { if (active(epoch)) action.value = ""; }
}
function onEnter(event) {
  if (event.isComposing || event.keyCode === 229 || event.shiftKey || event.altKey) return;
  event.preventDefault(); send();
}
function toggleMenu(open) {
  menuOpen.value = open;
  nextTick(() => open ? drawer.value?.querySelector(".a-drawer-close")?.focus() : menuButton.value?.focus());
}
function trapDrawer(event) {
  if (!menuOpen.value || event.key !== "Tab") return;
  const controls = [...drawer.value.querySelectorAll("button:not(:disabled), select:not(:disabled)")].filter(e => e.offsetParent !== null);
  if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1)?.focus(); }
  if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0]?.focus(); }
}
watch(() => props.token, async (key) => {
  const epoch = ++authEpoch;
  ++listSeq; ++detailSeq; ++feedSeq;
  items.value = []; triggerSettings.value = null; sessions.value = []; detail.value = null; allowed.value = []; projectsLoaded.value = false;
  action.value = ""; draft.value = ""; submission = null; drafts.clear();
  attentionError.value = historyError.value = detailError.value = actionError.value = "";
  menuOpen.value = false;
  if (!key) return;
  secret.value = ""; readAttention(); readHistory(); readDetail();
  try {
    const result = await request("/status", undefined, true);
    if (active(epoch)) allowed.value = result.allowed_chat_ids || [];
  } catch (err) { if (active(epoch) && !chat.value) attentionError.value = errorText(err); }
  finally { if (active(epoch)) projectsLoaded.value = true; }
}, {immediate: true});
watch([chat, selected], ([group, id], [oldGroup, oldId]) => {
  if (oldGroup && props.token && draft.value.trim()) drafts.set(draftKey(oldGroup, oldId), draft.value);
  draft.value = drafts.get(draftKey(group, id)) || "";
  if (!(submission?.chat === group && id && id === submission.id)) actionError.value = "";
  detailError.value = ""; menuOpen.value = false; detail.value = null; ++detailSeq;
  if (oldGroup !== group) { sessions.value = []; historyError.value = ""; expanded.value = false; readHistory(group); }
  readDetail(id);
  if (page.value) page.value.scrollTop = 0;
});
onMounted(() => { timer = setInterval(() => {
  if (!props.token || document.hidden) return;
  if (++ticks % 6 === 0) { readAttention(); readHistory(); if (selected.value && !pending.value) readDetail(); }
  if (pending.value && !detailLoading.value) readDetail();
}, 4000); });
onBeforeUnmount(() => { alive = false; ++authEpoch; clearInterval(timer); });
</script>

<template>
  <div class="assistant-home" data-testid="assistant-home" @keydown.esc="menuOpen && toggleMenu(false)">
    <main class="a-main" :inert="menuOpen">
      <header class="a-header">
        <div class="a-header-title">
          <button v-if="selected && token" class="a-brand" type="button" aria-label="返回助理首页" @click="go(chat)">
            <AssistantMark /><span>飞书项目助理</span>
          </button>
          <div v-else class="a-brand"><AssistantMark /><span>飞书项目助理</span></div>
          <span v-if="selected && token" class="a-current-title">{{ title }}</span>
        </div>
        <div v-if="token" class="a-header-actions">
          <button
            v-if="selected"
            class="a-top-new"
            type="button"
            aria-label="新对话"
            :disabled="!!action"
            @click="startNew"
          >
            <Icon name="plus" :size="17" /><span>新对话</span>
          </button>
          <button
            ref="menuButton"
            class="a-history-trigger"
            type="button"
            aria-label="最近对话"
            aria-haspopup="dialog"
            aria-controls="assistant-history-drawer"
            :aria-expanded="menuOpen"
            @click="toggleMenu(true)"
          >
            <Icon name="clock" :size="17" /><span>最近对话</span>
          </button>
          <button class="a-workspace-link" type="button" @click="workspace">
            项目工作台 <span aria-hidden="true">↗</span>
          </button>
        </div>
      </header>
      <div class="a-workarea" :class="{ 'is-thread': token && selected, 'is-login': !token }">
        <div v-if="!token" class="a-login a-page-width">
          <AssistantMark class="a-hero-mark" />
          <h1>连接你的项目助理</h1>
          <p>
            {{
              destinationLabel
                ? "连接后继续查看「" + destinationLabel + "」。"
                : "在这里收到项目提醒，接着聊聊你关心的事。"
            }}
          </p>
          <form @submit.prevent="connect">
            <label for="assistant-token">本地管理密钥</label>
            <div class="a-login-entry">
              <input
                id="assistant-token"
                v-model="secret"
                type="password"
                autocomplete="off"
                placeholder="输入密钥"
                :disabled="connecting"
                required
              />
              <button type="submit" class="a-primary" :disabled="connecting || !secret.trim()">
                {{ connecting ? "正在连接…" : "连接助理" }}<span aria-hidden="true">→</span>
              </button>
            </div>
            <p v-if="loginError" class="a-error" role="alert">{{ loginError }}</p>
          </form>
        </div>
        <template v-else>
          <section v-if="!selected" class="a-welcome a-page-width">
            <AssistantMark class="a-hero-mark" />
            <h1>今天想先聊什么？</h1>
          </section>
          <div v-else ref="page" class="a-scroll">
            <div class="a-thread a-page-width">
              <p v-if="detailError" class="a-error" role="alert">
                {{ detailError }} <button class="a-link" @click="readDetail()">重新读取</button>
              </p>
              <p v-if="!detail && detailLoading" class="a-empty" role="status">正在打开对话…</p>
              <section v-if="detail?.alert_context" class="a-origin" data-testid="alert-context">
                <small
                  ><Icon name="file" :size="14" />来自主动提醒<span v-if="detail.alert_context.evidence_revision && !detail.alert_context.alert_id?.startsWith('deadline:')">
                    · 第 {{ detail.alert_context.evidence_revision }} 版</span
                  ></small
                >
                <h2>{{ detail.alert_context.title }}</h2>
                <p>{{ detail.alert_context.summary }}</p>
                <p v-if="detail.alert_context.state === 'updated'">
                  提醒依据已由第 {{ detail.alert_context.origin_revision }} 版更新至第
                  {{ detail.alert_context.evidence_revision }} 版。
                </p>
                <p
                  v-if="
                    detail.alert_context.state === 'catching_up' ||
                    detail.alert_context.evidence_status === 'catching_up'
                  "
                >
                  新群消息正在整理，以下是上次已核实的依据。
                </p>
                <details v-if="detail.alert_context.sources?.length">
                  <summary>查看提醒依据 · {{ detail.alert_context.sources.length }}</summary>
                  <blockquote v-for="(source, i) in detail.alert_context.sources" :key="i">
                    <small>{{ source.label }}</small
                    >{{ source.quote || (source.source === "task" ? "表中此栏为空" : "原文暂不可用") }}
                  </blockquote>
                </details>
              </section>
              <p v-if="detail && !detail.turns.length" class="a-empty">
                {{ detail.alert_context ? "可以直接追问这项工作。" : "写下第一个问题。" }}
              </p>
              <article
                v-for="turn in detail?.turns || []"
                :key="turn.request_id"
                class="a-turn"
                data-testid="question-turn"
              >
                <div class="a-user-msg"><span class="a-sr">你的问题</span>{{ turn.question }}</div>
                <div class="a-reply">
                  <AssistantMark class="a-reply-mark" />
                  <div class="a-reply-body">
                    <AssistantAnswer v-if="turn.answer" :text="turn.answer.answer" />
                    <p v-else-if="turn.retry?.after" role="status">
                      准备于 {{ new Date(turn.retry.after).toLocaleTimeString("zh-CN") }} 自动重试。
                    </p>
                    <p v-else-if="['pending', 'running'].includes(turn.status)" class="a-thinking" role="status">
                      {{ turn.status === "pending" ? "等待处理" : "正在核对项目资料"
                      }}<span aria-hidden="true">…</span>
                    </p>
                    <p v-else class="a-error" role="alert">
                      {{ turn.error || "本轮未能完成回答。" }}
                      <button
                        v-if="
                          ['failed', 'needs_attention'].includes(turn.status) && turn.sequence === detail.revision
                        "
                        type="button"
                        class="a-link"
                        :disabled="!!action || pending"
                        @click="retryTurn(turn)"
                      >
                        重新回答
                      </button>
                    </p>
                    <p v-if="turn.answer?.follow_up" class="a-follow">{{ turn.answer.follow_up }}</p>
                    <TaskReminderReceipt v-if="turn.task_reminder" :receipt="turn.task_reminder"/>
                    <details v-if="turn.answer?.citations?.length" class="a-sources">
                      <summary>查看依据 · {{ turn.answer.citations.length }}</summary>
                      <blockquote v-for="(cite, i) in turn.answer.citations" :key="i">
                        <small v-if="cite.label">{{ cite.label }}</small
                        >{{ cite.quote }}
                      </blockquote>
                    </details>
                    <small v-if="turn.context_current === false" class="a-stale">项目资料已有更新。</small>
                  </div>
                </div>
              </article>
            </div>
          </div>
          <div class="a-composer-wrap" :class="{ 'a-entry-composer': !selected }">
            <div class="a-page-width">
              <p v-if="actionError" class="a-error" role="alert">{{ actionError }}</p>
              <form class="a-composer" @submit.prevent="send">
                <label class="a-sr" for="assistant-question">你的问题</label>
                <textarea
                  id="assistant-question"
                  ref="input"
                  v-model="draft"
                  maxlength="4000"
                  rows="2"
                  @keydown.enter="onEnter"
                  :placeholder="selected ? '接着问，或交代要跟进的事…' : '查项目进展，或告诉我哪项任务需要催办…'"
                ></textarea>
                <button type="submit" class="a-send" aria-label="发送问题" :disabled="!readyToSend">
                  <svg width="19" height="19" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                    <path
                      d="M10 16V4m-6 6 6-6 6 6"
                      stroke="currentColor"
                      stroke-width="1.6"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    />
                  </svg>
                </button>
              </form>
              <p class="a-composer-note">
                {{
                  !chat
                    ? projectsLoaded
                      ? "需要先连接一个授权项目群"
                      : "正在读取项目群…"
                    : pending
                      ? "本轮回答完成后可以继续追问"
                      : "Enter 发送 · Shift + Enter 换行"
                }}
              </p>
            </div>
          </div>

          <section v-if="!selected" class="a-attention a-page-width" aria-label="主动提醒">
            <div class="a-section-title">
              <h2>主动提醒</h2>
              <label v-if="groups.length > 1" class="a-project"
                ><span class="a-sr">选择项目群</span
                ><select :value="chat" :disabled="!!action" @change="go($event.target.value)">
                  <option v-for="g in groups" :key="g" :value="g">{{ groupName(g) }}</option>
                </select></label
              >
              <span v-else-if="chat" class="a-project">{{ groupName(chat) }}</span>
            </div>
            <p v-if="attentionError" class="a-error" role="alert">
              {{ attentionError }} <button class="a-link" @click="readAttention">重新读取</button>
            </p>
            <p v-else-if="!groupItems.length" class="a-empty" role="status">
              {{
                feedLoading
                  ? "正在读取主动提醒…"
                  : chat
                    ? "当前项目暂无主动提醒。"
                    : projectsLoaded
                      ? "当前账号没有可用项目群。"
                      : "正在读取项目群…"
              }}
            </p>
            <button
              v-for="item in shownItems"
              :key="item.attention_id"
              class="a-reminder"
              type="button"
              data-testid="attention-item"
              :disabled="!!action"
              @click="openItem(item)"
            >
              <span class="a-item-copy">
                <span class="a-item-meta"
                  >{{ kinds[item.kind] || "项目提醒"
                  }}<template v-if="sourceText(item)"
                    ><i aria-hidden="true"></i>{{ sourceText(item) }}</template
                  ></span
                >
                <strong>{{ item.title }}</strong>
                <small>{{ item.questions?.find((q) => typeof q === "string" && q.trim()) || item.summary }}</small>
              </span>
              <span class="a-reminder-action"><span>聊聊这项</span><span aria-hidden="true">↗</span></span>
            </button>
            <button v-if="groupItems.length > 3" type="button" class="a-link" @click="expanded = !expanded">
              {{ expanded ? "收起" : "查看其余 " + (groupItems.length - 3) + " 项" }}
            </button>
            <details v-if="triggerSettings?.trigger_rules?.length" class="a-rules">
              <summary>哪些情况会主动提醒我？</summary>
              <p v-for="rule in triggerSettings.trigger_rules" :key="rule.name"><strong>{{ rule.name }}</strong> · {{ rule.description }}</p>
              <p v-if="clockCoverage">{{ clockCoverage.current
                ? '任务表现有 ' + clockCoverage.open_tasks + ' 项未关闭任务，其中 ' + clockCoverage.with_deadline + ' 项填写了截止日期。'
                : '正在等待任务表重新同步，定时提醒会在核对后继续。' }}</p>
              <p v-if="clockCoverage?.current">{{ clockCoverage.mode === 'date' ? '这张表的截止字段仅含日期，采用北京时间 09:00。'
                : clockCoverage.mode === 'datetime' ? '这张表的截止字段含时刻，采用表内指定的时间。'
                : '正在核对截止字段格式，格式明确后才会发送定时提醒。' }}</p>
              <p>{{ recipientNames.length ? '飞书私聊接收人：' + recipientNames.join('、') : '当前项目还没有可投递的私聊订阅。' }}</p>
            </details>
          </section>
        </template>
      </div>
    </main>
    <template v-if="menuOpen">
      <button
        type="button"
        class="a-backdrop"
        tabindex="-1"
        aria-label="收起最近对话"
        @click="toggleMenu(false)"
      ></button>
      <aside
        id="assistant-history-drawer"
        ref="drawer"
        class="a-history-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="assistant-history-heading"
        @keydown="trapDrawer"
      >
        <div class="a-history-heading">
          <h2 id="assistant-history-heading">最近对话</h2>
          <button type="button" class="a-icon a-drawer-close" aria-label="关闭最近对话" @click="toggleMenu(false)">
            <Icon name="close" />
          </button>
        </div>
        <div class="a-history-tools">
          <button type="button" class="a-new" :disabled="!!action" @click="startNew">
            <Icon name="plus" :size="16" />新对话
          </button>
          <label v-if="groups.length > 1" class="a-project"
            ><span class="a-sr">选择项目群</span
            ><select :value="chat" :disabled="!!action" @change="go($event.target.value)">
              <option v-for="g in groups" :key="g" :value="g">{{ groupName(g) }}</option>
            </select></label
          >
          <span v-else-if="chat" class="a-project">{{ groupName(chat) }}</span>
        </div>
        <nav class="a-history" aria-labelledby="assistant-history-heading">
          <p v-if="historyError" role="alert">
            {{ historyError }} <button class="a-link" @click="readHistory()">重试</button>
          </p>
          <p v-else-if="!recent.length">{{ historyLoading ? "正在读取…" : "还没有历史对话。" }}</p>
          <button
            v-for="s in recent"
            :key="s.id"
            type="button"
            data-testid="recent-session"
            class="a-recent"
            :aria-current="selected === s.id ? 'page' : undefined"
            :disabled="!!action"
            :title="s.title || '项目对话'"
            @click="go(chat, s.id)"
          >
            <span>{{ s.title || "项目对话 · " + dateText(s.created_at) }}</span><time>{{
              dateText(s.updated_at || s.created_at)
            }}</time>
          </button>
        </nav>
        <div class="a-history-foot">
          <button type="button" @click="workspace">项目工作台 <span aria-hidden="true">↗</span></button>
          <button type="button" @click="emit('logout')">退出连接</button>
        </div>
      </aside>
    </template>
  </div>
</template>

<style src="../assistant-home.css" scoped></style>
