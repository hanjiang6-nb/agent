<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import AssistantHome from "./components/AssistantHome.vue";
import AssistantMark from "./components/AssistantMark.vue";
import Icon from "./components/Icon.vue";
import ProjectBoardPanel from "./components/ProjectBoardPanel.vue";
import TaskWorkflowPanel from "./components/TaskWorkflowPanel.vue";
import ResponsibilityPanel from "./components/ResponsibilityPanel.vue";
import ProjectQuestionPanel from "./components/ProjectQuestionPanel.vue";
import ProjectAttentionPanel from "./components/ProjectAttentionPanel.vue";
const EngineeringPanel = defineAsyncComponent(() => import("./components/EngineeringPanel.vue"));

const projectViews = [
  { id: "assistant", label: "助理对话" },
  {
    id: "overview",
    label: "任务总览",
    description: "查看项目任务的进展、负责人和已登记的风险。",
  },
  {
    id: "conversations",
    label: "群聊理解",
    description: "看懂大家在聊什么，以及哪些口头任务已经落表。",
  },
  {
    id: "responsibilities",
    label: "职责与分派",
    description: "理解持续分工，查看身份、原话和适用范围。",
  },
  {
    id: "workflow",
    label: "任务跟进",
    description: "补全计划、提交结果、验收或退回，确认飞书同步结果。",
  },
  {
    id: "investigations",
    label: "持续调查",
    description: "先看当前结论，再按需展开证据和历史。",
  },
  {
    id: "context",
    label: "业务上下文",
    description: "查看当前项目的会话依据和待澄清事项。",
  },
  {
    id: "reviews",
    label: "分析审核",
    description: "核对当前分析，确认后才写入飞书风险表。",
  },
  {
    id: "sync",
    label: "消息与同步",
    description: "查找原始消息，检查数据是否及时同步。",
  },
];
const engineeringViews = [
  { id: "engineering", label: "研发效能", description: "用真实项目证据执行 Skill，核对产物、质量与效率。" },
  { id: "skills", label: "Skill 库", description: "编写、试运行、验收与发布，让有效的工作方法可以复用。" },
  { id: "knowledge", label: "项目知识库", description: "维护版本化知识，为每次执行提供可追溯的依据。" },
];
const allViews = [...projectViews, ...engineeringViews];
function viewFromHash() {
  const id = location.hash.slice(1);
  if (id.startsWith("analysis-")) return "reviews";
  if (id.startsWith("conversations?")) return "conversations";
  const section = id.split("?")[0];
  if (["", "messages", "questions", "assistant"].includes(section)) return "assistant";
  return allViews.find(v => v.id === section)?.id ?? "assistant";
}
const view = ref(viewFromHash());
function questionRoute() {
  const query = new URLSearchParams(location.hash.split("?")[1]);
  return { chat: query.get("chat") || "", session: query.get("session") || "" };
}
const questionTarget = ref(questionRoute());
const workspaceMenu = ref(null);
const menuTrigger = ref(null);
const primaryViews = [
  { id: "assistant", label: "对话" },
  { id: "overview", label: "任务" },
  { id: "reviews", label: "审阅" },
];
const moreViews = computed(() => projectViews.filter(v => !primaryViews.some(primary => primary.id === v.id)));
function closeMenu(event) {
  if (!workspaceMenu.value?.open) return;
  if (event.type === "pointerdown" && workspaceMenu.value.contains(event.target)) return;
  if (event.type === "keydown" && event.key !== "Escape") return;
  workspaceMenu.value.open = false;
  if (event.type === "keydown") menuTrigger.value?.focus();
}
function openQuestion({ chat, session } = {}) {
  const query = new URLSearchParams();
  if (chat) query.set("chat", chat);
  if (session) query.set("session", session);
  navigate(query.size ? "assistant?" + query : "assistant");
}
const currentView = computed(() => allViews.find((v) => v.id === view.value));
const isEngineeringView = computed(() => engineeringViews.some(v => v.id === view.value));
const directory = ref({ chats: {}, members: {} });
provide("employeeDirectory", directory);
const chatName = (id) => directory.value.chats[id] || "群名称未同步";
const senderName = (m) =>
  m.sender_type === "user"
    ? directory.value.members[m.chat_id]?.[m.sender_id] || "成员姓名未同步"
    : "应用通知";
let directoryTimer;
async function loadDirectory() {
  const current = token.value;
  if (!current) return;
  try {
    const r = await fetch("/api/v1/feishu/directory", {
      headers: { Authorization: "Bearer " + current },
      signal: AbortSignal.timeout(20000),
    });
    if (r.ok) {
      const data = await r.json();
      if (current === token.value) directory.value = data;
    }
  } catch {
    /* 名称不可用时保留业务数据，显示明确的降级名称。 */
  }
}
function navigate(id) {
  if (location.hash !== "#" + id) history.pushState(null, "", "#" + id);
  followHash();
  window.scrollTo({ top: 0 });
}
function followHash() {
  if (workspaceMenu.value) workspaceMenu.value.open = false;
  view.value = viewFromHash();
  questionTarget.value = questionRoute();
}
onMounted(() => {
  followHash();
  window.addEventListener("hashchange", followHash);
  document.addEventListener("pointerdown", closeMenu);
  document.addEventListener("keydown", closeMenu);
});
onBeforeUnmount(() => {
  window.removeEventListener("hashchange", followHash);
  document.removeEventListener("pointerdown", closeMenu);
  document.removeEventListener("keydown", closeMenu);
});
const token = ref("");
const loginError = ref("");
const connecting = ref(false);
let loginRequest;
const status = ref(null);
const items = ref([]);
const total = ref(0);
const error = ref("");
const loading = ref(false);
const offset = ref(0);
const chat = ref("");
const limit = 20;
let timer;
let controller;
let generation = 0;
const states = {
  not_started: "等待启动",
  waiting_for_allowlist: "等待配置测试群",
  syncing: "正在同步",
  polling: "最近一轮同步成功",
  permission_denied: "飞书权限未生效",
  sync_failed: "最近一轮同步失败",
  stopped: "同步已停止",
};
const stateLabel = computed(() =>
  !status.value
    ? "等待连接"
    : !status.value.process_alive && status.value.sync_state !== "not_started"
      ? "同步进程未响应"
      : states[status.value.sync_state] || status.value.sync_state,
);
const connected = computed(
  () =>
    status.value?.process_alive &&
    ["polling", "syncing"].includes(status.value.sync_state),
);
function date(value) {
  if (!value) return "暂无";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "short",
    timeStyle: "medium",
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
}
async function get(path, signal) {
  const response = await fetch(`/api/v1/feishu/${path}`, {
    signal,
    cache: "no-store",
    headers: { Authorization: `Bearer ${token.value}` },
  });
  const data = await response.json().catch(() => null);
  if (!response.ok)
    throw new Error(
      typeof data?.detail === "string"
        ? data.detail
        : `接口请求失败（${response.status}）`,
    );
  if (!data) throw new Error("接口没有返回有效数据");
  return data;
}
async function refresh() {
  if (!token.value || view.value !== "sync") return;
  const id = ++generation;
  controller?.abort();
  controller = new AbortController();
  const active = controller;
  const timeout = setTimeout(() => active.abort(), 12000);
  loading.value = true;
  error.value = "";
  try {
    const query = new URLSearchParams({
      limit: String(limit),
      offset: String(offset.value),
    });
    if (chat.value) query.set("chat_id", chat.value);
    const [s, messages] = await Promise.all([
      get("status", active.signal),
      get(`messages?${query}`, active.signal),
    ]);
    if (id !== generation) return;
    status.value = s;
    items.value = messages.items;
    total.value = messages.total;
  } catch (e) {
    if (id !== generation) return;
    error.value =
      e.name === "AbortError" ? "读取超时，请检查后端服务" : e.message;
    status.value = null;
    items.value = [];
    total.value = 0;
  } finally {
    clearTimeout(timeout);
    if (id === generation) loading.value = false;
  }
}
async function connect(value) {
  const credential = value?.trim();
  if (!credential || connecting.value) return;
  connecting.value = true;
  loginError.value = "";
  const request = new AbortController();
  loginRequest = request;
  const timeout = setTimeout(() => request.abort(), 12000);
  try {
    const response = await fetch("/api/v1/feishu/status", {
      headers: { Authorization: "Bearer " + credential },
      cache: "no-store",
      signal: request.signal,
    });
    if (response.status === 401 || response.status === 403) throw new Error("密钥无效，请重新输入。");
    if (!response.ok) throw new Error("暂时无法连接项目助理，请稍后重试。");
    const result = await response.json();
    if (loginRequest !== request) return;
    status.value = result;
    token.value = credential;
    loadDirectory();
    clearInterval(directoryTimer);
    directoryTimer = setInterval(loadDirectory, 300000);
  } catch (err) {
    if (loginRequest === request) loginError.value =
      err.name === "AbortError" ? "连接超时，请重试。" : err.message;
  } finally {
    clearTimeout(timeout);
    if (loginRequest === request) connecting.value = false;
  }
}
function logout() {
  ++generation;
  loginRequest?.abort();
  loginRequest = null;
  connecting.value = false;
  loginError.value = "";
  controller?.abort();
  clearInterval(timer);
  clearInterval(directoryTimer);
  directory.value = { chats: {}, members: {} };
  token.value = "";
  status.value = null;
  items.value = [];
  total.value = 0;
  error.value = "";
  loading.value = false;
  offset.value = 0;
  chat.value = "";
}
function changeChat() {
  offset.value = 0;
  refresh();
}
function page(direction) {
  offset.value += direction * limit;
  refresh();
}
watch([token, view], () => {
  clearInterval(timer);
  ++generation;
  controller?.abort();
  loading.value = false;
  if (token.value && view.value === "sync") {
    refresh();
    timer = setInterval(refresh, 15000);
  }
});
onBeforeUnmount(logout);
</script>

<template>
  <AssistantHome v-if="view === 'assistant' || !token"
    :destination-label="view === 'assistant' ? '' : currentView.label"
    :token="token" :target="questionTarget" :connecting="connecting" :login-error="loginError"
    @connect="connect" @logout="logout" @navigate="navigate" @open-question="openQuestion"
  />
  <div v-else class="employee-shell">
    <header class="desk-bar">
      <div class="desk-bar-inner">
        <a class="desk-brand" href="#assistant" @click.prevent="navigate('assistant')">
          <AssistantMark /><span>飞书项目助理</span>
        </a>
        <nav class="desk-links" aria-label="项目导航">
          <a v-for="entry in primaryViews" :key="entry.id" :href="'#'+entry.id"
             :aria-current="view === entry.id ? 'page' : undefined"
             @click.prevent="navigate(entry.id)">{{ entry.label }}</a>
        </nav>
        <details ref="workspaceMenu" class="desk-menu">
          <summary ref="menuTrigger" aria-label="更多项目功能"><Icon name="menu" :size="18"/><span>更多</span></summary>
          <nav aria-label="更多项目功能" class="desk-menu-content">
            <button v-for="entry in moreViews" :key="entry.id" :aria-current="view === entry.id ? 'page' : undefined"
              @click="navigate(entry.id)">{{ entry.label }}</button>
            <template v-if="isEngineeringView">
              <button v-for="entry in engineeringViews" :key="entry.id" :aria-current="view === entry.id ? 'page' : undefined"
                @click="navigate(entry.id)">{{ entry.label }}</button>
            </template>
            <button class="desk-signout" @click="logout">退出工作台</button>
          </nav>
        </details>
      </div>
    </header>
    <main class="employee-main">
      <div class="employee-content">
        <div v-if="view !== 'reviews'" class="employee-heading">
          <div>
            <h1>{{ currentView.label }}</h1>
            <p class="employee-muted">{{ currentView.description }}</p>
          </div>
          <span
            v-if="view === 'sync'"
            class="connection-pill"
            :class="{ healthy: connected }"
            >{{ connected ? "群消息同步正常" : stateLabel }}</span
          >
        </div>
        <p v-if="error" role="alert" class="employee-error">
          {{ error }} <button @click="logout">重新输入密钥</button>
        </p>
          <EngineeringPanel v-if="isEngineeringView" :token="token" :view="view" />
          <TaskWorkflowPanel v-show="view === 'workflow'" :token="token" />
          <ResponsibilityPanel
            v-show="view === 'responsibilities'"
            :token="token"
          />
          <ProjectAttentionPanel v-if="view === 'overview'" :token="token" @open-question="openQuestion" />
          <ProjectBoardPanel
            v-show="['overview','conversations','investigations','reviews'].includes(view)"
            :token="token"
            :view="view"
            @navigate="navigate"
          />
          <ProjectQuestionPanel
            :token="token"
            :visible="view === 'context'"
            :target="questionTarget"
            @open-question="openQuestion"
          />
          <div v-if="view === 'sync'" class="source-view">
            <section class="employee-metrics">
              <article class="employee-panel">
                <span>同步状态</span
                ><strong :class="{ 'employee-good': connected }">{{
                  stateLabel
                }}</strong
                ><small>每 15 秒拉取；失败后 30 秒重试</small>
              </article>
              <article class="employee-panel">
                <span>已保存消息</span
                ><strong>{{ status ? total : "—" }}</strong
                ><small>按消息 ID 去重后的当前记录</small>
              </article>
              <article class="employee-panel">
                <span>已去重观察</span
                ><strong>{{ status?.duplicate_count ?? "—" }}</strong
                ><small>重叠窗口会再次读到相同消息</small>
              </article>
            </section>
            <section class="employee-panel employee-progress">
              <div>
                <h2>同步详情</h2>
                <p class="employee-muted">
                  首次同步最近 1 小时，之后从数据库游标继续，向前重叠 2
                  分钟。这里不代表全量历史已同步，也不保证捕获更早消息的编辑与撤回。
                </p>
              </div>
              <p
                v-if="status && !status.allowed_chat_ids.length"
                class="employee-warning"
              >
                尚未设置允许群，当前不会读取任何群消息。
              </p>
              <div
                v-for="c in status?.cursors || []"
                :key="c.chat_id"
                class="employee-cursor"
              >
                <strong>{{ chatName(c.chat_id) }}</strong>
                <details>
                  <summary>来源标识</summary>
                  <code>{{ c.chat_id }}</code>
                </details>
                <span
                  >已完成窗口截至 {{ date(c.completed_through * 1000) }}</span
                ><small>最近成功 {{ date(c.last_success_at) }}</small>
              </div>
              <p class="employee-muted">
                进程最近响应：{{ date(status?.process_heartbeat_at) }}
              </p>
            </section>
            <section class="employee-panel employee-messages">
              <div class="employee-list-heading">
                <h2>原始消息</h2>
                <button
                  :disabled="loading"
                  @click="
                    refresh();
                    loadDirectory();
                  "
                >
                  刷新</button
                ><label
                  >来源群
                  <select v-model="chat" @change="changeChat">
                    <option value="">全部授权群</option>
                    <option
                      v-for="id in status?.allowed_chat_ids || []"
                      :key="id"
                      :value="id"
                    >
                      {{ chatName(id) }}
                    </option>
                  </select></label
                >
              </div>
              <div v-if="!items.length" class="employee-empty">
                <strong>{{ loading ? "正在读取…" : "暂无已同步消息" }}</strong>
                <p>
                  请确认机器人已入群、权限已发布、允许群已配置，再在测试群发送一条消息。
                </p>
              </div>
              <article
                v-for="m in items"
                :key="m.message_id"
                class="employee-message"
              >
                <div class="employee-message-top">
                  <span>{{ senderName(m) }} · {{ chatName(m.chat_id) }}</span
                  ><time>{{ date(m.create_time_ms) }}</time>
                </div>
                <p v-if="m.deleted" class="employee-message-body">
                  此消息已撤回
                </p>
                <p
                  v-else-if="
                    m.sender_type === 'user' && (m.text?.length || 0) < 220
                  "
                  class="employee-message-body"
                >
                  {{ m.text || "非文字消息，原始结构已保存。" }}
                </p>
                <details v-else class="message-expand">
                  <summary>
                    {{
                      m.sender_type === "user" ? "长消息" : "应用 / 系统通知"
                    }}
                    · 展开全文
                  </summary>
                  <p class="employee-message-body">
                    {{ m.text || "此类型暂未解析文本。" }}
                  </p>
                </details>
                <details>
                  <summary>查看来源标识</summary>
                  <dl>
                    <dt>消息 ID</dt>
                    <dd>{{ m.message_id }}</dd>
                    <dt>群 ID</dt>
                    <dd>{{ m.chat_id }}</dd>
                    <dt>发送者 ID</dt>
                    <dd>{{ m.sender_id || "未提供" }}</dd>
                    <dt>入库时间</dt>
                    <dd>{{ date(m.received_at) }}</dd>
                    <dt>观察记录 ID</dt>
                    <dd>{{ m.last_observation_id }}</dd>
                  </dl>
                </details>
              </article>
              <footer class="employee-pagination">
                <span
                  >共 {{ total }} 条 · 第
                  {{ Math.floor(offset / limit) + 1 }} 页</span
                ><button :disabled="offset === 0 || loading" @click="page(-1)">
                  上一页</button
                ><button
                  :disabled="offset + limit >= total || loading"
                  @click="page(1)"
                >
                  下一页
                </button>
              </footer>
            </section>
          </div>
      </div>
    </main>
  </div>
</template>

<style src="./employee-workspace.css"></style>
