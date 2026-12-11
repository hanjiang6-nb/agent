<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  nextTick,
  ref,
  watch,
} from "vue";
import AnalysisReviewPanel from "./AnalysisReviewPanel.vue";
import Icon from "./Icon.vue";
import { readableText } from "../employee-display";
const props = defineProps({
  token: { type: String, required: true },
  tasks: { type: Array, default: () => [] },
  active: { type: Boolean, default: false },
});
const items = ref([]),
  error = ref(""),
  notice = ref(""),
  loading = ref(false),
  acting = ref(false);
const historyVisible = ref(false);
const selectedTask = ref("");
const selectedRun = ref("");
const composing = ref(false);
const heading = ref(null);
const backLink = ref(null);
const currentItems = computed(() =>
  items.value.filter((item) => !item.superseded),
);
const archive = computed(() => items.value.filter((item) => item.superseded));
const waiting = computed(
  () =>
    currentItems.value.filter((item) => item.review_status === "pending_review")
      .length,
);
const item = computed(() =>
  selectedRun.value
    ? items.value.find((item) => item.run_id === selectedRun.value)
    : currentItems.value[0],
);
const rows = computed(() =>
  historyVisible.value
    ? [...currentItems.value, ...archive.value]
    : currentItems.value,
);
function syncHash() {
  selectedRun.value = location.hash.startsWith("#analysis-")
    ? location.hash.slice(10)
    : "";
}
function aimAtReading() {
  nextTick(() => {
    if (
      props.active &&
      selectedRun.value &&
      window.matchMedia("(max-width: 780px)").matches
    ) {
      heading.value?.focus({ preventScroll: true });
      backLink.value?.scrollIntoView({ block: "start" });
    }
  });
}
watch([selectedRun, () => item.value?.run_id], aimAtReading);
watch(
  () => item.value?.superseded,
  (archived) => {
    if (archived && selectedRun.value) historyVisible.value = true;
  },
);
onMounted(() => {
  syncHash();
  window.addEventListener("hashchange", syncHash);
});
onBeforeUnmount(() => window.removeEventListener("hashchange", syncHash));
watch(
  () => props.active,
  (active) => {
    if (active) {
      syncHash();
      if (props.token && !loading.value) refresh();
    }
  },
);
const states = {
  pending: "等待分析",
  running: "分析中",
  succeeded: "分析完成",
  failed: "执行失败",
  needs_attention: "需人工处理",
};
const conclusions = {
  needs_confirmation: "发现待确认事项",
  no_clear_risk: "当前证据未发现明确风险",
  insufficient_evidence: "证据不足",
};
const categories = {
  information_gap: "信息缺失",
  schedule_risk: "计划风险",
  collaboration_risk: "协作风险",
  status_change: "状态变化",
};
const severities = { low: "低", medium: "中", high: "高" };
const coverageLabels = {
  no_source_chat: "未关联来源群",
  messages_stale: "群消息同步过期，未使用群消息",
  no_related_messages: "当前没有明确关联的群消息",
  agent_semantic: "根据对话上下文关联群消息",
  matched_by_task_identifier_or_title: "历史版本：按任务编号或名称关联群消息",
};
function reviewState(entry) {
  if (entry.superseded) return "历史分析";
  if (entry.review?.decision === "confirmed") return "已确认";
  if (entry.review?.decision === "rejected") return "已驳回";
  if (entry.review_status === "pending_review") return "待审阅";
  return states[entry.status] || "状态待核对";
}
function taskTitle(entry) {
  return (
    entry.task.fields["任务名称"] ||
    entry.task.fields["任务编号"] ||
    "未命名任务"
  );
}
const shortStamp = (value) =>
  new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
let controller,
  generation = 0;
const stamp = (value) =>
  value
    ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "暂无";
async function request(path, options = {}) {
  const response = await fetch("/api/v1/feishu/project" + path, {
    ...options,
    cache: "no-store",
    headers: { Authorization: `Bearer ${props.token}` },
  });
  const data = await response.json();
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : data.detail?.message || `请求失败（${response.status}）`,
    );
  return data;
}
async function refresh() {
  const id = ++generation;
  controller?.abort();
  if (!props.token) {
    items.value = [];
    error.value = "";
    loading.value = false;
    return;
  }
  const active = new AbortController();
  controller = active;
  const timeout = setTimeout(() => active.abort(), 10000);
  loading.value = true;
  try {
    const data = await request("/analyses", { signal: active.signal });
    if (id === generation) {
      items.value = data.items;
      error.value = "";
    }
  } catch (e) {
    if (id === generation)
      error.value =
        e.name === "AbortError" ? "分析列表刷新超时，保留上次结果" : e.message;
  } finally {
    clearTimeout(timeout);
    if (id === generation) loading.value = false;
  }
}
async function act(path) {
  const token = props.token;
  acting.value = true;
  error.value = "";
  notice.value = "";
  try {
    const data = await request(path, {
      method: "POST",
      signal: AbortSignal.timeout(10000),
    });
    if (props.token !== token) return;
    notice.value = data.reused
      ? "已找到原有调查。"
      : "已加入调查，助理正在准备分析。";
    await refresh();
  } catch (e) {
    if (props.token === token) error.value = e.message;
  } finally {
    acting.value = false;
  }
}
watch(
  () => props.token,
  () => {
    items.value = [];
    notice.value = "";
    selectedTask.value = "";
    syncHash();
    if (props.active) refresh();
  },
  { immediate: true },
);
const timer = setInterval(() => {
  if (props.active && props.token && !loading.value) refresh();
}, 10000);
onBeforeUnmount(() => {
  ++generation;
  clearInterval(timer);
  controller?.abort();
});
</script>

<template>
  <section
    class="review-inbox"
    aria-labelledby="review-heading"
    :class="{ 'is-reading': selectedRun }"
  >
    <div class="ri-intro">
      <div>
        <h1 id="review-heading">
          审阅收件箱<span class="ri-heading-dot" aria-hidden="true">.</span>
        </h1>
        <p v-if="items.length">
          {{
            waiting
              ? waiting + " 项分析等你确认。"
              : "当前没有等待确认的分析。"
          }}已确认的风险会同步到飞书。
        </p>
      </div>
      <button
        type="button"
        class="ri-compose"
        :aria-expanded="composing"
        aria-controls="review-compose"
        @click="composing = !composing"
      >
        <Icon :name="composing ? 'close' : 'plus'" :size="16" />{{
          composing ? "收起" : "发起调查"
        }}
      </button>
    </div>
    <form
      v-if="composing"
      id="review-compose"
      class="ri-compose-form"
      @submit.prevent="
        act('/tasks/' + encodeURIComponent(selectedTask) + '/analysis')
      "
    >
      <label for="ri-task">调查哪项任务？</label>
      <select id="ri-task" v-model="selectedTask" required>
        <option value="">请选择任务</option>
        <option
          v-for="task in tasks"
          :key="task.record_id"
          :value="task.record_id"
        >
          {{
            task.fields["任务名称"] || task.fields["任务编号"] || "未命名任务"
          }}
        </option>
      </select>
      <button class="ri-primary" :disabled="acting || !selectedTask">
        开启调查
      </button>
    </form>
    <p v-if="notice" class="ri-notice" role="status">{{ notice }}</p>
    <p v-if="error" class="ri-problem" role="alert">
      {{ error }}
      <button
        type="button"
        class="ri-link"
        :disabled="loading"
        @click="refresh"
      >
        重新读取
      </button>
    </p>
    <div class="ri-layout">
      <div class="ri-library">
        <div class="ri-index-heading">
          <h2>当前事项</h2>
          <span>{{ currentItems.length }}</span>
        </div>
        <nav class="ri-mail-list" aria-label="选择审阅事项">
          <template v-for="(entry, index) in rows" :key="entry.run_id">
            <p
              v-if="entry.superseded && index === currentItems.length"
              class="ri-archive-label"
            >
              以往的分析
            </p>
            <a
              class="ri-mail"
              :class="{ 'ri-selected': item?.run_id === entry.run_id }"
              :href="'#analysis-' + entry.run_id"
              :aria-current="item?.run_id === entry.run_id ? 'true' : undefined"
            >
              <span class="ri-mail-meta"
                ><span>{{ reviewState(entry) }}</span
                ><time :datetime="entry.created_at">{{
                  shortStamp(entry.created_at)
                }}</time></span
              >
              <strong>{{ taskTitle(entry) }}</strong>
              <span class="ri-excerpt" v-if="entry.report?.summary">{{
                readableText(entry.report.summary)
              }}</span>
            </a>
          </template>
        </nav>
        <p v-if="!currentItems.length" class="ri-empty">
          {{
            loading && !items.length
              ? "正在读取分析…"
              : "当前没有可审阅的事项。"
          }}
        </p>
        <button
          v-if="archive.length"
          class="ri-history"
          type="button"
          :aria-expanded="historyVisible"
          @click="historyVisible = !historyVisible"
        >
          <Icon name="clock" :size="15" />{{
            historyVisible ? "收起历史分析" : "查看历史分析"
          }}<span>{{ archive.length }}</span>
        </button>
      </div>
      <div class="ri-reading">
        <a class="ri-back" ref="backLink" href="#reviews"
          ><Icon name="back" :size="15" />全部审阅事项</a
        >
        <template v-if="item">
          <div class="ri-letter-meta">
            <span class="ri-nib" aria-hidden="true"
              ><Icon name="spark" :size="16" /></span
            ><span>项目助理</span><i aria-hidden="true"></i
            ><time :datetime="item.created_at">{{
              stamp(item.created_at)
            }}</time>
          </div>
          <h2 class="ri-title" ref="heading" tabindex="-1">
            {{ taskTitle(item) }}
          </h2>
          <p class="ri-letter-state">
            <span
              :class="{
                'ri-awaiting':
                  !item.superseded && item.review_status === 'pending_review',
              }"
              >{{ reviewState(item) }}</span
            ><span>{{
              item.trigger === "evidence"
                ? "新证据续查"
                : item.trigger === "change"
                  ? "任务变更触发"
                  : "手动发起"
            }}</span>
          </p>
          <p v-if="item.superseded" class="ri-notice">
            任务或证据已有更新，此处展示当时的分析。
          </p>
          <p v-if="item.error" class="ri-problem">{{ item.error }}</p>
          <button
            v-if="
              ['failed', 'needs_attention'].includes(item.status) &&
              !item.superseded &&
              item.attempts < 3
            "
            type="button"
            :disabled="acting"
            @click="act('/analyses/' + item.run_id + '/retry')"
          >
            重试分析（已执行 {{ item.attempts }} 次）
          </button>
          <div v-if="item.report" class="ri-summary">
            <h3>{{ conclusions[item.report.conclusion] || "分析结论" }}</h3>
            <p>{{ readableText(item.report.summary) }}</p>
          </div>
          <details
            v-if="item.report"
            :key="'findings-' + item.run_id"
            class="ri-fold ri-findings"
          >
            <summary>
              <Icon name="layers" :size="17" /><strong>分析发现与证据</strong
              ><span>{{ item.report.findings.length }} 项</span
              ><Icon class="ri-chevron" name="down" :size="15" />
            </summary>
            <div
              v-for="(finding, index) in item.report.findings"
              :key="index"
              class="ri-finding"
            >
              <h4>
                {{ categories[finding.category] }}
                <small>{{ severities[finding.severity] }}优先级</small>
              </h4>
              <p>{{ readableText(finding.description) }}</p>
              <blockquote v-for="(evidence, i) in finding.evidence" :key="i">
                <cite
                  >{{ evidence.source === "task" ? "任务字段" : "群消息" }}
                  {{ evidence.field || "" }}</cite
                >
                {{ evidence.quote || "（字段为空）" }}
              </blockquote>
              <p v-if="finding.suggested_action">
                <b>建议</b>　{{ readableText(finding.suggested_action) }}
              </p>
            </div>
            <p
              v-for="(limit, i) in item.report.limitations"
              :key="i"
              class="ri-note"
            >
              {{ readableText(limit) }}
            </p>
          </details>
          <KeepAlive>
            <AnalysisReviewPanel
              v-if="item.report"
              :key="item.run_id"
              :item="item"
              :token="token"
              @updated="refresh"
            />
          </KeepAlive>
          <details :key="'sources-' + item.run_id" class="ri-fold">
            <summary>
              <Icon name="file" :size="17" /><strong>原始资料与执行记录</strong
              ><Icon class="ri-chevron" name="down" :size="15" />
            </summary>
            <p class="ri-note">
              {{
                coverageLabels[item.coverage.reason] || "消息关联方式未记录"
              }}
              · {{ item.evidence.messages.length }} 条群消息
            </p>
            <dl class="ri-fields">
              <template
                v-for="(value, key) in item.evidence.task.fields"
                :key="key"
                ><dt>{{ key }}</dt>
                <dd>
                  {{ value === "" || value == null ? "未填写" : value }}
                </dd></template
              >
            </dl>
            <blockquote
              v-for="message in item.evidence.messages"
              :key="message.message_id"
            >
              <cite>群消息 · {{ stamp(Number(message.create_time_ms)) }}</cite
              >{{ message.text }}<small>{{ message.message_id }}</small>
            </blockquote>
            <p class="ri-note">
              任务记录 {{ item.task.record_id }} ·
              {{
                item.evidence_version == null
                  ? "原有分析"
                  : "证据版本 " + item.evidence_version
              }}
            </p>
            <p v-if="item.report" class="ri-note">
              模型调用 {{ item.rounds }} 轮<span v-if="item.tools.length">
                · {{ item.tools.join("、") }}</span
              >
            </p>
          </details>
        </template>
        <p v-else-if="loading && !items.length" class="ri-empty" role="status">
          正在读取分析…
        </p>
        <p v-else-if="selectedRun" class="ri-empty">
          此项分析未出现在当前可读取的记录中。<a href="#reviews">返回收件箱</a>
        </p>
        <p v-else class="ri-empty">
          {{
            archive.length
              ? "可以打开历史分析查阅以往的判断。"
              : "有新的项目分析时，会显示在这里。"
          }}
        </p>
      </div>
    </div>
  </section>
</template>

<style src="./review-inbox.css"></style>
