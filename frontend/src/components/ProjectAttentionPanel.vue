<script setup>
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import { reminderDeliveryText, reminderSubscriptionText } from "../employee-display.js";

const props = defineProps({ token: { type: String, required: true } });
const emit = defineEmits(["open-question"]);
const directory = inject("employeeDirectory");
const data = ref(null);
const loadError = ref("");
const actionError = ref("");
const status = ref("");
const busy = ref("");
const loading = ref(false);
const expanded = ref(false);
const visibleItems = computed(() => expanded.value ? data.value.items : data.value.items.slice(0, 3));
let mounted = true;
let version = 0;
let poll;
const priorityLabels = { high: "高优先级", medium: "中优先级", normal: "一般" };
const kindLabels = {
  risk_review: "风险待复核",
  evidence_needed: "待补充证据",
  coordination_blocker: "协作受阻",
  deadline_approaching: "截止前提醒",
  deadline_due: "截止节点提醒",
  deadline_overdue: "逾期跟进",
};
const stamp = (value) => value
  ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })
  : "时间未记录";
const chatName = (id) => directory.value.chats[id] || "项目群名称尚未同步";
const memberKey = (sub) => sub.project_chat_id + "/" + sub.user_open_id;
async function request(path, options = {}) {
  const response = await fetch("/api/v1/feishu/project" + path, {
    ...options,
    headers: { Authorization: "Bearer " + props.token, "Content-Type": "application/json" },
    signal: AbortSignal.timeout(20000),
    cache: "no-store",
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = result.detail || result.error;
    throw new Error(typeof detail === "string" ? detail : detail?.message || "请求失败，请刷新后重试");
  }
  return result;
}
async function reload() {
  const current = ++version;
  loading.value = true;
  try {
    const result = await request("/attention");
    if (current === version) {
      data.value = result;
      loadError.value = "";
    }
  } catch (err) {
    if (current === version) loadError.value = err.message;
  } finally {
    if (current === version) loading.value = false;
  }
}
async function changeSubscription(sub) {
  if (busy.value || (!sub.enabled && !sub.can_enable)) return;
  busy.value = memberKey(sub);
  status.value = actionError.value = "";
  try {
    await request("/attention/subscriptions", {
      method: "PUT",
      body: JSON.stringify({
        project_chat_id: sub.project_chat_id, user_open_id: sub.user_open_id, enabled: !sub.enabled,
      }),
    });
    status.value = `${sub.name}的项目提醒已${sub.enabled ? "关闭" : "开启"}。`;
    await reload();
  } catch (err) {
    actionError.value = err.message;
    await reload();
  } finally {
    busy.value = "";
  }
}
async function openQuestion(item) {
  if (busy.value) return;
  busy.value = item.attention_id;
  status.value = actionError.value = "";
  try {
    const session = await request("/questions", {
      method: "POST",
      body: JSON.stringify({
        chat_id: item.project_chat_id, alert_id: item.attention_id, evidence_version: item.evidence_version,
      }),
    });
    if (mounted) emit("open-question", { chat: session.chat_id, session: session.id });
  } catch (err) {
    actionError.value = err.message;
    await reload();
  } finally {
    busy.value = "";
  }
}
watch(() => props.token, () => {
  clearInterval(poll);
  data.value = null;
  if (props.token) {
    reload();
    poll = setInterval(() => { if (!loading.value && !busy.value) reload(); }, 15000);
  }
}, { immediate: true });
onBeforeUnmount(() => { mounted = false; ++version; clearInterval(poll); });
</script>

<template>
  <section class="employee-panel attention-panel" aria-label="需要关注">
    <header class="attention-heading">
      <h2>需要关注</h2>
      <button type="button" :disabled="loading" @click="reload">刷新提醒</button>
    </header>
    <p v-if="loadError" class="employee-error" role="alert">{{ loadError }}</p>
    <p v-if="actionError" class="employee-error" role="alert">{{ actionError }}</p>
    <p v-if="status" role="status">{{ status }}</p>
    <p v-if="!data && loading">正在读取项目提醒…</p>
    <template v-if="data">
      <p v-if="!data.items.length" class="employee-muted">当前没有需要关注的项目事项。</p>
      <article v-for="item in visibleItems" :key="item.attention_id" class="attention-item">
        <small>{{ chatName(item.project_chat_id) }} · {{ kindLabels[item.kind] || "项目提醒" }}</small>
        <h3><span v-if="item.priority" :class="['priority', item.priority]">{{ priorityLabels[item.priority] || item.priority }}</span>{{ item.title }}</h3>
        <p>{{ item.summary }}</p>
        <small>证据更新于 {{ stamp(item.updated_at) }} · 第 {{ item.evidence_version }} 版</small>
        <details>
          <summary>查看依据与待澄清事项（{{ item.evidence.length }} 条依据）</summary>
          <blockquote v-for="e in item.evidence" :key="e.source + e.id + e.quote">
            <small>{{ e.label || (e.source === "message" ? "群内消息" : "项目任务") }}</small><br>{{ e.quote || (e.source === "task" ? "表中此栏为空" : "原文暂不可用") }}
          </blockquote>
          <p v-if="!item.evidence.length">当前没有可展示的来源原文。</p>
          <ul v-if="item.questions?.length"><li v-for="q in item.questions" :key="q">{{ q }}</li></ul>
        </details>
        <div class="delivery">
          <small v-if="!item.delivery.length">此版提醒暂无私聊投递记录。</small>
          <template v-else>
            <p v-for="d in item.delivery" :key="d.name + d.updated_at">
              {{ d.name }} · {{ reminderDeliveryText(d) }} · {{ stamp(d.updated_at) }}
            </p>
            <small>投递记录只说明消息送达情况。已读、接单和处理结果需要另有反馈。</small>
          </template>
        </div>
        <button type="button" :disabled="!!busy" @click="openQuestion(item)">就此追问</button>
      </article>
      <button v-if="data.items.length > 3" type="button" :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? "收起更多事项" : "查看其余 " + (data.items.length - 3) + " 项" }}
      </button>
      <details class="subscriptions">
        <summary>管理项目提醒的私聊订阅</summary>
        <dl v-if="data?.trigger_rules?.length" class="trigger-rules">
          <template v-for="rule in data.trigger_rules" :key="rule.name">
            <dt>{{ rule.name }}</dt><dd>{{ rule.description }}</dd>
          </template>
        </dl>
        <p>开启后，数字助理可主动向该成员私发此项目的关注事项。</p>
        <p v-if="!data.subscriptions.length">当前项目暂无已授权的私聊接收人。</p>
        <div v-for="sub in data.subscriptions" :key="memberKey(sub)" class="subscription">
          <div><strong>{{ sub.name }}</strong><br><small>{{ chatName(sub.project_chat_id) }} · {{ reminderSubscriptionText(sub) }}</small></div>
          <button type="button" :disabled="!!busy || (!sub.enabled && !sub.can_enable)" @click="changeSubscription(sub)">
            {{ sub.enabled ? "关闭订阅" : "开启私聊提醒" }}
          </button>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.attention-panel { margin-bottom: 24px; padding: 22px; }
.attention-heading, .subscription { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.attention-heading h2 { margin: 0; }
.attention-item { border-top: 1px solid var(--border); padding: 16px 0; margin-top: 12px; }
.attention-item h3 { margin: 5px 0; overflow-wrap: anywhere; }
.priority { display: inline-block; font-size: 12px; padding: 2px 7px; border: 1px solid var(--border); border-radius: 6px; margin: 0 8px 2px 0; vertical-align: middle; color: var(--muted); }
.priority.high { color: var(--accent); border-color: #d3ac93; }
.delivery { margin: 10px 0; }
.delivery p { margin: 2px 0; }
.attention-item blockquote { padding-left: 12px; border-left: 2px solid var(--border); margin: 8px 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.subscriptions { border-top: 1px solid var(--border); padding-top: 12px; }
.subscription { padding: 8px 0; }
</style>
