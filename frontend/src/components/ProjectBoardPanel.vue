<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import ProjectAnalysisPanel from "./ProjectAnalysisPanel.vue";
import InvestigationPanel from "./InvestigationPanel.vue";
import ConversationPanel from "./ConversationPanel.vue";

const props = defineProps({
  token: { type: String, required: true },
  view: { type: String, default: "overview" },
});
const emit = defineEmits(["navigate"]);
const counts = computed(() => ({
  total: board.value?.tasks.length || 0,
  active:
    board.value?.tasks.filter((t) => text(t.fields["状态"]) === "进行中")
      .length || 0,
  done:
    board.value?.tasks.filter((t) => text(t.fields["状态"]) === "已完成")
      .length || 0,
}));
const board = ref(null);
const error = ref("");
const loading = ref(false);
let controller;
let generation = 0;
const syncLabels = {
  never_synced: "尚未完成首次同步",
  current: "后台同步正常",
  stale: "同步已超过 90 秒未更新",
  error: "同步失败，保留上次成功数据",
};
const changeLabels = {
  baseline: "初始快照",
  created: "发现新增",
  updated: "字段变更",
  deleted: "确认删除",
  restored: "重新出现",
};
const stamp = (value) =>
  value
    ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "暂无";
const showValue = (value) =>
  value == null || value === ""
    ? "空"
    : typeof value === "object"
      ? JSON.stringify(value)
      : String(value);
function text(value) {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map((v) => v?.text || "").join("");
  return "—";
}
function date(value) {
  return typeof value === "number"
    ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai" }).format(
        new Date(value),
      )
    : "未设定";
}
async function refresh() {
  const id = ++generation;
  controller?.abort();
  if (!props.token) {
    board.value = null;
    error.value = "";
    loading.value = false;
    return;
  }
  const active = new AbortController();
  controller = active;
  const timeout = setTimeout(() => active.abort(), 45000);
  loading.value = true;
  error.value = "";
  try {
    const response = await fetch("/api/v1/feishu/project", {
      headers: { Authorization: `Bearer ${props.token}` },
      signal: active.signal,
      cache: "no-store",
    });
    const data = await response.json();
    if ([401, 403].includes(response.status) && id === generation)
      board.value = null;
    if (!response.ok)
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : `${data.detail?.message || data.error?.message || "读取失败"}（${data.detail?.code || data.error?.code || response.status}）`,
      );
    if (id === generation) board.value = data;
  } catch (e) {
    if (id === generation)
      error.value =
        e.name === "AbortError"
          ? "刷新超时，保留上次显示，请注意同步时间"
          : e.message;
  } finally {
    clearTimeout(timeout);
    if (id === generation) loading.value = false;
  }
}
watch(
  () => props.token,
  () => {
    board.value = null;
    refresh();
  },
  { immediate: true },
);
const timer = setInterval(() => {
  if (props.token && !loading.value) refresh();
}, 15000);
onBeforeUnmount(() => {
  clearInterval(timer);
  ++generation;
  controller?.abort();
});
</script>

<template>
  <section class="project-board" aria-label="项目风险协作">
    <ConversationPanel v-if="view === 'conversations'" :token="token" />
    <ProjectAnalysisPanel
      v-show="view === 'reviews'"
      :active="view === 'reviews'"
      :token="token"
      :tasks="board?.tasks || []"
    />
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <template v-if="board">
      <div v-show="view === 'overview'">
        <section class="board-metrics" aria-label="任务统计">
          <article>
            <span>全部任务</span><strong>{{ counts.total }}</strong>
          </article>
          <article>
            <span>正在进行</span><strong>{{ counts.active }}</strong>
          </article>
          <article>
            <span>已完成</span><strong>{{ counts.done }}</strong>
          </article>
        </section>
        <div class="board-sync-line">
          <span>{{ syncLabels[board.task_sync.status] }}</span
          ><small>更新于 {{ stamp(board.task_sync.last_success_at) }}</small
          ><button @click="refresh" :disabled="loading">刷新任务</button>
        </div>
        <details class="sync-diagnostics">
          <summary>同步详情</summary>
          <p
            :class="{ error: board.task_sync.status !== 'current' }"
            role="status"
          >
            {{ syncLabels[board.task_sync.status] }} · 上次成功：{{
              stamp(board.task_sync.last_success_at)
            }}
            · 已完成 {{ board.task_sync.scan_count }} 次扫描
            <span v-if="board.task_sync.error_code"
              >（{{ board.task_sync.error_code }}）</span
            >
          </p>
          <p>
            后台约每 15
            秒检查任务表，关闭网页仍会继续；此处显示本地快照。轮询间的短暂变更可能无法捕获。
          </p>
        </details>
        <div class="section-title">
          <h3>项目任务（{{ board.tasks.length }}）</h3>
          <a :href="board.tasks_url" target="_blank" rel="noopener noreferrer"
            >在飞书编辑任务 ↗</a
          >
        </div>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>任务</th>
                <th>状态</th>
                <th>截止日期</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="task in board.tasks" :key="task.record_id">
                <td>
                  <strong>{{ text(task.fields["任务名称"]) }}</strong
                  ><small
                    v-if="!text(task.fields['任务编号']).startsWith('ORAL-')"
                    >{{ text(task.fields["任务编号"]) }}</small
                  ><small v-else>来自群聊的口头任务</small>
                </td>
                <td>
                  <span class="status-badge">{{
                    text(task.fields["状态"])
                  }}</span>
                </td>
                <td>{{ date(task.fields["截止日期"]) }}</td>
                <td>
                  <button @click="emit('navigate', 'investigations')">
                    查看调查
                  </button>
                </td>
              </tr>
              <tr v-if="!board.tasks.length">
                <td colspan="4">
                  {{
                    board.task_sync.last_success_at
                      ? "上次同步未发现任务。"
                      : "等待后台完成首次同步…"
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <details class="changes">
          <summary>最近 {{ board.task_changes.length }} 条任务观测记录</summary>
          <article
            v-for="change in board.task_changes"
            :key="change.id"
            class="risk"
          >
            <strong
              >{{ text((change.after || change.before)?.["任务编号"]) }} ·
              {{ changeLabels[change.kind] }} · v{{ change.version }}</strong
            >
            <p>{{ stamp(change.observed_at) }}（本系统发现时间）</p>
            <p v-for="field in change.changed_fields" :key="field">
              {{ field }}：{{ showValue(change.before?.[field]) }} →
              {{ showValue(change.after?.[field]) }}
            </p>
          </article>
        </details>
      </div>
      <InvestigationPanel v-show="view === 'investigations'" :token="token" />
      <div v-show="view === 'overview'">
        <div class="section-title">
          <h3>风险跟进（{{ board.risks?.length ?? "未知" }}）</h3>
          <a :href="board.risks_url" target="_blank" rel="noopener noreferrer"
            >在飞书确认与反馈 ↗</a
          >
        </div>
        <p v-if="board.risk_error" role="alert" class="error">
          风险表读取失败（{{ board.risk_error }}），不影响后台任务快照展示。
        </p>
        <article v-for="risk in board.risks" :key="risk.record_id" class="risk">
          <div>
            <strong>{{
              text(risk.fields["处理状态"]) === "已确认"
                ? "已登记风险"
                : "待确认风险"
            }}</strong
            ><span
              >{{ text(risk.fields["处理状态"]) }} ·
              {{ text(risk.fields["风险等级"]) }}</span
            >
          </div>
          <p>{{ text(risk.fields["风险说明"]) }}</p>
          <details>
            <summary>查看证据与反馈</summary>
            <p>风险编号：{{ text(risk.fields["风险编号"]) }}</p>
            <p>
              {{ text(risk.fields["证据来源"]) }}：{{
                text(risk.fields["证据标识"])
              }}
            </p>
            <p>人工反馈：{{ text(risk.fields["人工反馈"]) }}</p>
          </details>
        </article>
        <p v-if="board.risks && !board.risks.length">
          暂无风险记录。空表不表示已完成风险分析。
        </p>
      </div>
    </template>
  </section>
</template>
