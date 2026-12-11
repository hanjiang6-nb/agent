<script setup>
import { ref, watch, onBeforeUnmount } from "vue";
import { readableText } from "../employee-display";
const props = defineProps({ token: { type: String, required: true } });
const items = ref([]),
  error = ref("");
let controller,
  generation = 0;
const labels = {
  investigating: "调查中",
  waiting_evidence: "等待新证据",
  needs_review: "待人工审核",
  monitoring: "持续观察",
  needs_attention: "执行需处理",
  source_unavailable: "来源暂不可用",
};
const events = {
  evidence_changed: "发现证据变化",
  execution_queued: "开始新一轮",
  result_published: "更新当前结论",
  result_superseded: "旧结果只归档",
  execution_failed: "执行失败",
  execution_retried: "重试当前轮次",
  source_unavailable: "暂停观察",
  human_reviewed: "人工已处理",
  result_invalid: "结果需核对",
};
const stamp = (v) =>
  v
    ? new Date(v).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "尚未观察";
async function refresh() {
  const id = ++generation;
  controller?.abort();
  if (!props.token) {
    items.value = [];
    error.value = "";
    return;
  }
  const active = new AbortController();
  controller = active;
  const timeout = setTimeout(() => active.abort(), 10000);
  try {
    const response = await fetch("/api/v1/feishu/project/investigations", {
      cache: "no-store",
      signal: active.signal,
      headers: { Authorization: `Bearer ${props.token}` },
    });
    const data = await response.json();
    if (!response.ok)
      throw new Error(data.detail?.message || "调查事项读取失败");
    if (id === generation) {
      items.value = data.items;
      error.value = "";
    }
  } catch (e) {
    if (id === generation)
      error.value =
        e.name === "AbortError" ? "刷新超时，保留上次结果" : e.message;
  } finally {
    clearTimeout(timeout);
  }
}
watch(
  () => props.token,
  () => {
    items.value = [];
    refresh();
  },
  { immediate: true },
);
const timer = setInterval(refresh, 5000);
onBeforeUnmount(() => {
  ++generation;
  clearInterval(timer);
  controller?.abort();
});
</script>
<template>
  <section class="investigations" aria-label="持续调查事项">
    <h3>持续调查事项</h3>
    <p class="subtle">新证据到来后继续调查；查看结论后可进入人工审核。</p>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-if="!items.length">尚无调查事项。</p>
    <article v-for="item in items" :key="item.id">
      <header>
        <strong>{{ item.task["任务名称"] }}</strong
        ><span>{{ labels[item.status] }}</span>
      </header>
      <p class="subtle">
        关联 {{ item.message_count }} 条消息 · 更新于
        {{ stamp(item.observed_at) }}
      </p>
      <p v-if="!item.source_current || item.error_code" class="error">
        来源尚未恢复，保留历史结果（{{ item.error_code || "任务同步过期" }}）
      </p>

      <p v-if="item.active_run_id">
        本轮{{
          item.active_run_status === "pending" ? "等待 Worker" : "正在执行"
        }}；期间的新证据会先保存，再合并到下一轮。
      </p>
      <template v-if="item.report">
        <p v-if="!item.result_current" class="error">
          以下为历史结论，新证据尚未形成当前结果，请勿直接据此处理。
        </p>
        <p>{{ readableText(item.report.summary) }}</p>
        <details v-if="item.report.follow_up">
          <summary>后续判断依据</summary>
          <p>{{ readableText(item.report.follow_up.reason) }}</p>
        </details>
        <ul v-if="item.report.follow_up?.questions?.length">
          <li
            v-for="question in item.report.follow_up.questions"
            :key="question"
          >
            待澄清：{{ readableText(question) }}
          </li>
        </ul>
      </template>
      <details>
        <summary>证据版本与来源</summary>
        <p>
          事项 {{ item.id }} · 证据版本 {{ item.evidence_version }} · 已发布版本
          {{ item.published_version }}
        </p>
        <p v-if="item.delta">
          最近变化：任务 v{{ item.delta.task_version_before ?? "初始" }} → v{{
            item.delta.task_version_after
          }}，新增 {{ item.delta.added_messages.length }} 条消息，更新
          {{ item.delta.changed_messages.length }} 条消息。
        </p>
      </details>
      <a
        v-if="item.published_run_id"
        :href="`#analysis-${item.published_run_id}`"
        >查看分析与审核 →</a
      >
      <details>
        <summary>调查时间线（最近 {{ item.events.length }} 项）</summary>
        <ol>
          <li v-for="event in item.events" :key="event.id">
            {{ stamp(event.created_at) }} · 证据 {{ event.evidence_version }} ·
            {{ events[event.kind] || event.kind }}
            <span v-if="event.detail.code"> · {{ event.detail.code }}</span
            ><span v-if="event.detail.run_evidence_version"
              >（旧执行使用证据 {{ event.detail.run_evidence_version }}）</span
            >
          </li>
        </ol>
      </details>
      <details>
        <summary>执行历史（最近 {{ item.history.length }} 轮）</summary>
        <p v-for="run in item.history" :key="run.run_id">
          <a :href="`#analysis-${run.run_id}`"
            >{{
              run.evidence_version === null
                ? "迁移前分析"
                : `证据版本 ${run.evidence_version}`
            }}
            · 查看这一轮分析 →</a
          >
        </p>
      </details>
    </article>
  </section>
</template>
