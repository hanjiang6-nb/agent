<script setup>
import TaskReminderReceipt from "./TaskReminderReceipt.vue";
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
const props = defineProps({ token: String, visible: Boolean, target: Object });
const emit = defineEmits(["open-question"]);
const directory = inject("employeeDirectory");
const chats = computed(() => Object.entries(directory.value.chats || {}));
const chat = ref("");
const sessions = ref([]);
const selected = ref("");
const conversation = ref(null);
const context = ref(null);
const question = ref("");
const error = ref("");
const busy = ref(false);
const pending = computed(() =>
  conversation.value?.turns.some(
    (t) => ["pending", "running"].includes(t.status) || Boolean(t.retry?.after),
  ),
);
const openQuestions = computed(() =>
  (context.value?.last_interpretation.questions || []).filter(
    (q) => q.status === "open",
  ),
);
let timer;
let generation = 0;
let submitted = null;
async function api(path, options = {}) {
  const r = await fetch("/api/v1/feishu/project" + path, {
    ...options,
    headers: {
      Authorization: "Bearer " + props.token,
      "Content-Type": "application/json",
    },
    signal: AbortSignal.timeout(20000),
  });
  const value = await r.json();
  if (!r.ok)
    throw new Error(
      value.detail?.message || value.detail || "请求失败，请重试",
    );
  return value;
}
async function refresh() {
  if (!props.token || !chat.value || !props.visible) return;
  const current = generation;
  try {
    const [memory, list, detail] = await Promise.all([
      api(`/chats/${encodeURIComponent(chat.value)}/context`),
      api(`/questions?chat_id=${encodeURIComponent(chat.value)}`),
      selected.value ? api(`/questions/${selected.value}`) : null,
    ]);
    if (current !== generation) return;
    if (detail && detail.chat_id !== chat.value)
      throw new Error("这段问答属于其他项目群，请从原提醒重新进入。");
    context.value = memory;
    sessions.value = list;
    conversation.value = detail;
    error.value = "";
  } catch (e) {
    if (current === generation) error.value = e.message;
  }
}
async function newSession() {
  if (busy.value || !chat.value) return;
  busy.value = true;
  const current = generation;
  try {
    const data = await api("/questions", {
      method: "POST",
      body: JSON.stringify({ chat_id: chat.value }),
    });
    if (current !== generation) return;
    emit("open-question", { chat: data.chat_id, session: data.id });
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
async function send() {
  if (!question.value.trim() || busy.value || pending.value || !selected.value)
    return;
  busy.value = true;
  const current = generation;
  const text = question.value.trim();
  // 网络超时后重试复用请求号，避免产生第二轮相同提问。
  if (
    !submitted ||
    submitted.question !== text ||
    submitted.session !== selected.value
  )
    submitted = {
      request_id: crypto.randomUUID(),
      question: text,
      expected_revision: conversation.value.revision,
      session: selected.value,
    };
  try {
    const { session, ...body } = submitted;
    await api(`/questions/${session}/turns`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (current !== generation) return;
    question.value = "";
    submitted = null;
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
async function retry(turn) {
  if (busy.value || pending.value) return;
  busy.value = true;
  try {
    await api(`/questions/${selected.value}/turns/${turn.request_id}/retry`, {
      method: "POST",
    });
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
watch(
  [() => props.visible, () => props.token],
  () => {
    generation++;
    clearInterval(timer);
    if (!props.token) {
      conversation.value = null;
      context.value = null;
      selected.value = "";
      sessions.value = [];
      submitted = null;
    }
    if (props.visible && props.token) {
      refresh();
      timer = setInterval(refresh, 4000);
    }
  },
  { immediate: true },
);
watch(
  [chats, () => props.target, () => props.visible, () => props.token],
  () => {
    if (!props.visible || !props.token) return;
    const nextChat = props.target?.chat || chats.value[0]?.[0] || "";
    const nextSession = props.target?.session || "";
    if (chat.value === nextChat && selected.value === nextSession) return;
    generation++;
    if (chat.value !== nextChat) {
      context.value = null;
      sessions.value = [];
    }
    chat.value = nextChat;
    selected.value = nextSession;
    conversation.value = null;
    question.value = "";
    submitted = null;
    error.value = "";
    refresh();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  generation++;
  clearInterval(timer);
});
const stateName = (s) =>
  ({
    pending: "排队中",
    running: "结合项目上下文回答中…",
    failed: "回答失败",
    needs_attention: "需要检查执行记录",
  })[s] || s;
</script>

<template>
  <section v-if="visible" class="project-questions">
    <div class="employee-panel context-controls">
      <label
        >项目群
        <select :value="chat" :disabled="busy" @change="emit('open-question', { chat: $event.target.value })">
          <option v-for="[id, name] in chats" :key="id" :value="id">
            {{ name }}
          </option>
        </select></label
      >
      <label
        >问答会话
        <select :value="selected" :disabled="busy" @change="emit('open-question', { chat, session: $event.target.value })">
          <option value="">选择会话</option>
          <option v-if="selected && !sessions.some(s => s.id === selected)" :value="selected">当前会话</option>
          <option v-for="s in sessions" :key="s.id" :value="s.id">
            {{ new Date(s.created_at).toLocaleString() }} · {{ s.revision }} 轮
          </option>
        </select></label
      >
      <button :disabled="busy || !chat" @click="newSession">新对话</button>
      <button @click="refresh">刷新</button>
    </div>
    <p v-if="error" class="employee-warning" role="alert">{{ error }}</p>
    <div class="question-layout">
      <div class="employee-panel question-chat">
        <h2>问项目，也可以接着追问</h2>
        <article v-if="conversation?.alert_context" class="question-origin">
          <small>
            本次追问来自项目提醒
            <template v-if="conversation.alert_context.state === 'unavailable'"> · 原提醒已退出当前关注列表</template>
            <template v-else-if="conversation.alert_context.state === 'updated'">
              · 证据已从第 {{ conversation.alert_context.origin_revision }} 版更新至第 {{ conversation.alert_context.evidence_revision }} 版
            </template>
            <template v-else> · 第 {{ conversation.alert_context.evidence_revision }} 版证据</template>
          </small>
          <h3>{{ conversation.alert_context.title }}</h3>
          <p v-if="conversation.alert_context.state === 'catching_up' || conversation.alert_context.evidence_status === 'catching_up'" role="status">
            新群消息正在整理，以下是上次已核实的依据。
          </p>
          <p v-if="conversation.alert_context.summary">{{ conversation.alert_context.summary }}</p>
          <details v-if="conversation.alert_context.sources?.length">
            <summary>查看提醒来源（{{ conversation.alert_context.sources.length }} 条）</summary>
            <blockquote v-for="source in conversation.alert_context.sources" :key="source.source + source.id + source.quote">
              <small>{{ source.label }}</small><br>{{ source.quote || (source.source === "task" ? "表中此栏为空" : "原文暂不可用") }}
            </blockquote>
          </details>
        </article>
        <p class="employee-muted">
          读取当前任务、职责和群讨论。工作台按当前管理身份保存会话；此处提问不会发布任务或发到群里。
        </p>
        <p v-if="!selected">
          点击“新对话”，例如询问“谁负责测试？”，再追问“他接单了吗？”
        </p>
        <article
          v-for="turn in conversation?.turns || []"
          :key="turn.request_id"
          class="question-turn"
        >
          <div class="question-user">
            <small>你 · 第 {{ turn.sequence }} 轮</small>
            <p>{{ turn.question }}</p>
          </div>
          <div class="question-answer">
            <small>数字助理</small>
            <p>{{ turn.answer?.answer || stateName(turn.status) }}</p>
            <TaskReminderReceipt v-if="turn.task_reminder" :receipt="turn.task_reminder"/>
            <p v-if="turn.answer?.follow_up" class="follow-up">
              需要你补充：{{ turn.answer.follow_up }}
            </p>
            <p v-if="turn.context_current === false" class="employee-muted">
              项目来源已有更新；继续提问会读取最新上下文。
            </p>
            <details v-if="turn.answer?.citations?.length">
              <summary>
                查看回答依据（{{ turn.answer.citations.length }}）
              </summary>
              <blockquote v-for="(cite, n) in turn.answer.citations" :key="n">
                {{ cite.quote }}
              </blockquote>
            </details>
            <p v-if="turn.error" class="employee-warning">{{ turn.error }}</p>
            <p v-if="turn.retry?.after" class="employee-muted">
              将于
              {{ new Date(turn.retry.after).toLocaleTimeString() }} 自动重试
              （第 {{ turn.retry.attempt + 1 }} /
              {{ turn.retry.max_retries }} 次），无需手动操作。
            </p>
            <p
              v-else-if="turn.retry?.state === 'exhausted'"
              class="employee-warning"
            >
              自动重试次数已用完，失败记录已保留，请检查原因后再重试。
            </p>
            <button
              v-if="
                ['failed', 'needs_attention'].includes(turn.status) &&
                turn.sequence === conversation.revision
              "
              :disabled="busy || pending"
              @click="retry(turn)"
            >
              保留历史，重新回答
            </button>
          </div>
        </article>
        <form v-if="selected" @submit.prevent="send">
          <label for="project-question">你的问题</label
          ><textarea
            id="project-question"
            v-model="question"
            rows="3"
            maxlength="4000"
            placeholder="可以接着上一轮问，不需要重述全部背景"
            :disabled="pending || busy"
          /><button
            class="employee-primary"
            :disabled="!conversation || busy || pending || !question.trim()"
          >
            {{ pending ? "正在回答" : "发送" }}
          </button>
        </form>
      </div>
      <aside class="employee-panel context-card">
        <h2>助理当前记住的业务</h2>
        <small>会话状态第 {{ context?.revision || 0 }} 版</small>
        <p v-if="context?.retry?.after" class="employee-muted">
          会话理解将在
          {{ new Date(context.retry.after).toLocaleTimeString() }} 自动重试，
          无需重新发送群消息。
        </p>
        <p
          v-else-if="context?.retry?.state === 'exhausted'"
          class="employee-warning"
        >
          会话理解的自动重试已用完，需要检查失败原因。
        </p>
        <p v-if="context?.source_status !== 'current'" class="employee-muted">
          {{
            context?.source_status === "processing"
              ? "正在结合新消息更新理解。"
              : "当前展示已保存的业务状态，最新来源仍待同步或整理。"
          }}
        </p>
        <h3>正在讨论</h3>
        <p
          v-for="f in context?.last_interpretation.focus || []"
          :key="f.topic_id"
        >
          {{ f.title }}
        </p>
        <h3>项目职责</h3>
        <p v-for="d in context?.responsibilities || []" :key="d.id">
          {{ d.work_type }}：{{ d.person?.name || d.subject || "身份待确认" }}
        </p>
        <h3>待澄清</h3>
        <p v-if="!openQuestions.length">当前没有已记录的未决会话问题。</p>
        <article v-for="q in openQuestions" :key="q.id">
          <strong>{{ q.question }}</strong>
          <p>{{ q.interpretation }}</p>
          <blockquote>{{ q.evidence.quote }}</blockquote>
        </article>
        <h3>任务中的待确认事项</h3>
        <article v-for="t in context?.tasks || []" :key="t.id">
          <strong>{{ t.title }}</strong>
          <p v-for="issue in t.workflow?.issues || []" :key="issue">
            {{ issue }}
          </p>
        </article>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.context-controls {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: 16px;
}
.context-controls label {
  display: flex;
  gap: 8px;
  align-items: center;
}
.question-layout {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr);
  gap: 20px;
}
.question-chat,
.context-card {
  padding: 24px;
}
.question-origin { border-left: 3px solid var(--accent); padding: 10px 16px; margin: 12px 0; background: var(--surface-raised); }
.question-origin h3 { margin: 4px 0; }
.question-turn {
  border-top: 1px solid var(--border);
  padding: 20px 0;
}
.question-user {
  background: var(--surface-raised);
  border-radius: 12px;
  padding: 12px 16px;
  margin-bottom: 14px;
}
.question-answer {
  padding: 0 16px;
}
.question-answer p,
.question-user p {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.7;
}
.question-chat textarea {
  display: block;
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  margin: 10px 0;
  font: inherit;
}
.context-card h3 {
  margin-top: 24px;
}
blockquote {
  margin: 10px 0;
  padding-left: 12px;
  border-left: 3px solid #c2a184;
  overflow-wrap: anywhere;
}
.follow-up {
  background: var(--dot-soft);
  padding: 10px;
  border-radius: 8px;
}
@media (max-width: 900px) {
  .question-layout {
    grid-template-columns: 1fr;
  }
}
</style>
