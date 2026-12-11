<script setup>
import { nextTick, ref, watch, onMounted, onBeforeUnmount } from "vue";
import { contributionRoles, useDisplayNames, readableText } from "../employee-display";
const { chatName, personName } = useDisplayNames();
const filter = ref("task");
const operationLabels = {
  notify_chat: "回传表格变更至群聊",
  create_task: "登记口头任务",
  update_task: "更新表格进展",
  resolution: "人工处理同步冲突",
};
const props = defineProps({ token: { type: String, required: true } });
const groups = ref([]),
  error = ref(""),
  editing = ref(null),
  resolving = ref(null),
  busy = ref(false),
  notice = ref("");
let controller,
  generation = 0;
const labels = {
  task: "任务会话",
  responsibility: "持续分工",
  coordination: "业务协调",
  chitchat: "闲聊会话",
  uncertain: "指代待明确",
};
const states = {
  pending: "等待同步",
  queued: "已排队",
  synced: "已同步",
  conflict: "两边修改冲突",
  needs_confirmation: "结果待核验",
  source_retracted: "来源变化，暂停写入",
  remote_deleted: "表格记录已删除",
  waiting_snapshot: "等待表格采集",
  ready: "等待发送",
  sending: "正在发送",
  succeeded: "已核验完成",
  blocked: "授权阻止",
  superseded: "旧计划作废",
};
const progress = {
  announced: "已口头发布",
  in_progress: "正在执行",
  testing: "进入测试",
  completed: "已报完成",
  cancelled: "已报取消",
  unclear: "进展不明",
};
async function request(path, payload) {
  const r = await fetch("/api/v1/feishu/project" + path, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${props.token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  const d = await r.json();
  if (!r.ok) throw new Error(d.detail?.message || "请求失败");
  return d;
}
async function refresh() {
  if (!props.token) return;
  const id = ++generation;
  controller?.abort();
  const active = new AbortController();
  controller = active;
  const timer = setTimeout(() => active.abort(), 10000);
  try {
    const r = await fetch("/api/v1/feishu/project/conversations", {
      cache: "no-store",
      signal: active.signal,
      headers: { Authorization: `Bearer ${props.token}` },
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail?.message || "会话读取失败");
    if (id === generation) {
      groups.value = d.items;
      error.value = "";
    }
  } catch (e) {
    if (id === generation)
      error.value =
        e.name === "AbortError" ? "刷新超时，保留上次结果" : e.message;
  } finally {
    clearTimeout(timer);
  }
}
function edit(group, topic) {
  editing.value = {
    chat: group.chat_id,
    topic: topic.id,
    title: topic.title,
    source_hash: group.source_hash,
    expected_revision: topic.feedback_revision,
    reason: "",
  };
  notice.value = "";
  nextTick(() => document.getElementById(feedbackInputId(group.chat_id, topic.id))?.focus());
}
const feedbackInputId = (chat, topic) => `topic-feedback-${chat}-${topic}`;
const focusNotice = ref("");
let openedHash = "";
function openLinkedTopic() {
  const hash = location.hash;
  if (hash === openedHash || !hash.startsWith("#conversations?")) return;
  const params = new URLSearchParams(hash.slice(hash.indexOf("?") + 1));
  const group = groups.value.find(g => g.chat_id === params.get("chat"));
  const topic = group?.topics?.find(t => t.id === params.get("topic"));
  if (group?.status !== "current" || !topic) {
    focusNotice.value = "原话题暂未出现在当前会话版本中。请等待会话更新后核对。";
    return;
  }
  openedHash = hash;
  focusNotice.value = "";
  filter.value = topic.kind;
  edit(group, topic);
}
watch(groups, openLinkedTopic);
onMounted(() => window.addEventListener("hashchange", openLinkedTopic));
async function save() {
  busy.value = true;
  try {
    const e = editing.value;
    await request(`/conversations/${e.chat}/topics/${e.topic}/feedback`, {
      source_hash: e.source_hash,
      expected_revision: e.expected_revision,
      reason: e.reason,
    });
    editing.value = null;
    notice.value = "复核意见已保存，Agent 将结合原始对话重新整理。";
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
async function retry(chat) {
  busy.value = true;
  try {
    await request(`/conversations/${chat}/retry`, {});
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
async function resolve() {
  busy.value = true;
  try {
    const e = resolving.value;
    await request(`/oral-tasks/${e.id}/resolve-conflict`, {
      expected_conflict_hash: e.hash,
      choice: e.choice,
      reason: e.reason,
    });
    resolving.value = null;
    notice.value = "冲突处理已记录，后台继续同步。";
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
watch(
  () => props.token,
  () => {
    ++generation;
    controller?.abort();
    groups.value = [];
    editing.value = null;
    resolving.value = null;
    error.value = "";
    refresh();
  },
  { immediate: true },
);
const poll = setInterval(refresh, 5000);
onBeforeUnmount(() => {
  ++generation;
  clearInterval(poll);
  controller?.abort();
  window.removeEventListener("hashchange", openLinkedTopic);
});
const text = (group, id) =>
  group.messages.find((m) => m.message_id === id)?.text || "原文不可用";
</script>
<template>
  <section class="conversations" aria-label="群会话与口头任务">
    <div class="section-title">
      <h2>从讨论到任务</h2>
      <span class="subtle">保留原话，支持复核</span>
    </div>
    <div class="filter-bar" role="group" aria-label="会话筛选">
      <button
        v-for="(label, key) in {
          task: '任务讨论',
          responsibility: '持续分工',
          coordination: '业务协调',
          chitchat: '闲聊',
          uncertain: '待明确',
          all: '全部话题',
        }"
        :key="key"
        :aria-pressed="filter === key"
        @click="filter = key"
      >
        {{ label }}
      </button>
    </div>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="focusNotice" role="status">{{ focusNotice }}</p>
    <div v-for="group in groups" :key="group.chat_id">
      <div class="group-heading">
        <strong>{{ chatName(group.chat_id) }}</strong>
        <details>
          <summary>群来源</summary>
          <code>{{ group.chat_id }}</code>
        </details>
      </div>
      <template v-if="group.status !== 'current'"
        ><p>
          正在整理新的会话上下文（{{
            group.error_code
          }}），旧理解暂停用于新写入。
        </p>
        <button
          v-if="group.error_code === 'ASSOCIATION_FAILED'"
          @click="retry(group.chat_id)"
          :disabled="busy"
        >
          重试会话整理
        </button></template
      >
      <template v-else>
        <p class="subtle">
          {{ group.topics.length }} 个话题 ·
          {{ group.messages.length }} 条原始消息
        </p>
        <p
          v-if="
            !group.topics.some((t) => filter === 'all' || t.kind === filter)
          "
          class="empty-state"
        >
          当前没有{{
            filter === "task"
              ? "任务讨论"
              : filter === "chitchat"
                ? "闲聊"
                : "待明确的话题"
          }}。
        </p>
        <article
          v-for="topic in group.topics.filter(
            (t) => filter === 'all' || t.kind === filter,
          )"
          :key="topic.id"
          :class="topic.kind"
        >
          <header>
            <strong>{{ topic.title }}</strong><span>{{
              labels[topic.kind]
            }}</span>
          </header>
          <p>{{ readableText(topic.summary) }}</p>
          <template v-if="topic.task"
            ><p>
              口头代号：{{ topic.task.label || "未指定" }} ·
              {{ progress[topic.task.reported_status] }}
            </p>
            <p>任务目标：{{ topic.task.goal }}</p></template
          >
          <details v-if="topic.kind === 'task'">
            <summary>为什么关联这条表格任务？</summary>
            <p>{{ readableText(topic.binding.reason) }}</p>
          </details>
          <details>
            <summary>查看 {{ topic.contributions.length }} 段对话依据</summary>
            <div
              v-for="(c, index) in topic.contributions"
              :key="c.message_id + index"
              class="utterance"
            >
              <span
                >{{ contributionRoles[c.role] || "群内原话" }} ·
                {{
                  personName(
                    group.chat_id,
                    group.messages.find((m) => m.message_id === c.message_id)
                      ?.sender_id,
                  )
                }}</span
              >
              <blockquote>{{ c.quote }}</blockquote>
              <p>{{ readableText(c.reason) }}</p>
              <details>
                <summary>查看完整消息及来源</summary>
                <p>{{ text(group, c.message_id) }}</p>
                <small>{{ c.message_id }}</small>
              </details>
            </div>
          </details>
          <details class="technical">
            <summary>来源与版本</summary>
            <p>
              会话 {{ topic.id }} · 理解版本 {{ topic.version }} ·
              {{ group.model }}
            </p>
          </details>
          <button @click="edit(group, topic)" :disabled="busy">纠正理解</button>
          <form v-if="editing?.chat === group.chat_id && editing.topic === topic.id" @submit.prevent="save" aria-label="会话复核">
            <h4>复核：{{ editing.title }}</h4>
            <label
              >说明哪些话属于哪个任务，或指出任务目标的理解问题<textarea
                :id="feedbackInputId(group.chat_id, topic.id)"
                v-model="editing.reason"
                minlength="5"
                maxlength="1000"
                required
              /></label
            ><button :disabled="busy">保存并重新理解</button
            ><button type="button" @click="editing = null">取消</button>
          </form>
        </article>
        <div
          v-show="filter === 'task' || filter === 'all'"
          class="oral-section"
        >
          <h3>已识别的口头任务</h3>
          <p v-if="!group.oral_tasks.length">当前没有识别到口头任务。</p>
          <article
            v-for="task in group.oral_tasks"
            :key="task.id"
            class="task-sync"
          >
            <header>
              <strong>{{ task.fields.title }}</strong><span>{{
                task.sync_blocked_by_review
                  ? "暂停同步 · 等待核实"
                  : states[task.sync_state] || task.sync_state
              }}</span>
            </header>
            <p class="subtle">
              发布者：{{
                personName(group.chat_id, task.fields.publisher_id)
              }}
              · 口头代号：{{ task.fields.label || "未指定" }}
            </p>
            <p>
              口述进展：{{ progress[task.fields.reported_status] }} ·
              表格当前状态：{{ task.table_fields["状态"] || "尚未登记" }}
            </p>
            <a
              v-if="task.remote_url"
              :href="task.remote_url"
              target="_blank"
              rel="noopener noreferrer"
              >打开飞书任务记录 ↗</a
            >
            <details class="technical">
              <summary>任务来源标识</summary>
              <p>任务 {{ task.id }}</p>
              <p>发布者 {{ task.fields.publisher_id }}</p>
              <p>飞书记录 {{ task.remote_record_id || "尚未登记" }}</p>
            </details>
            <div v-if="task.sync_state === 'conflict'" class="error">
              <p>双方修改了同一字段，尚未覆盖任何一方：</p>
              <p v-for="(values, key) in task.conflicts.fields" :key="key">
                {{ key }}：上次 {{ values.base }}；群侧 {{ values.chat }}；表格
                {{ values.table }}
              </p>
              <button
                @click="
                  resolving = {
                    id: task.id,
                    hash: task.conflict_hash,
                    choice: 'table',
                    reason: '',
                  }
                "
              >
                处理同步冲突
              </button>
            </div>
            <p
              v-if="
                [
                  'needs_confirmation',
                  'source_retracted',
                  'remote_deleted',
                ].includes(task.sync_state)
              "
              class="error"
            >
              保留原始证据与表格记录，等待核对；不会盲目重复创建或删除任务。
            </p>
          </article>
        </div>
        <details class="audit-log">
          <summary>
            同步与消息发送记录（{{ group.sync_operations.length }}）
          </summary>
          <p v-for="op in group.sync_operations" :key="op.key">
            {{ operationLabels[op.kind] || "同步操作" }} ·
            {{ states[op.state] || op.state }} ·
            {{
              new Date(op.created_at).toLocaleString("zh-CN", {
                timeZone: "Asia/Shanghai",
              })
            }}
            <span v-if="op.error_code">（{{ op.error_code }}）</span>
          </p>
        </details>
        <details>
          <summary>会话复核意见（{{ group.feedback.length }}）</summary>
          <p v-for="f in group.feedback" :key="f.topic_id">
            {{
              group.topics.find((t) => t.id === f.topic_id)?.title || "历史话题"
            }}
            · 第 {{ f.revision }} 次复核 · {{ f.reason }}
          </p>
        </details>
      </template>
    </div>
    <form v-if="resolving" @submit.prevent="resolve" aria-label="同步冲突处理">
      <h4>处理同步冲突</h4>
      <label
        >采用哪一侧<select v-model="resolving.choice">
          <option value="table">保留表格修改</option>
          <option value="chat">采用群里的任务更新</option>
        </select></label
      ><label
        >处理依据<textarea
          v-model="resolving.reason"
          minlength="5"
          maxlength="500"
          required
        /></label
      ><button :disabled="busy">记录决定并继续同步</button
      ><button type="button" @click="resolving = null">取消</button>
    </form>
  </section>
</template>
