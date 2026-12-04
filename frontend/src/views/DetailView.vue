<script setup>
import { ref, watch, onMounted, onBeforeUnmount } from "vue";
import { api } from "../../api.js";
import { useResource } from "../composables/useResource.js";
import { validateList, formatDate, safeUrl } from "../format.js";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
import EmptyState from "../components/EmptyState.vue";
import StatusBadge from "../components/StatusBadge.vue";
const props = defineProps({ runId: { type: String, required: true } });
const replyText = ref(''), replyBusy = ref(false), replyError = ref(null);
let replyKey = '', replyPayload = '';
async function sendReply() {
  if (replyBusy.value || !replyText.value.trim()) return;
  const body = {text: replyText.value.trim(), expected_version: run.value.conversation_version};
  const payload = JSON.stringify(body);
  if (replyError.value?.uncertain && payload !== replyPayload) {
    replyError.value = {message: '上次回复结果未知，请先刷新确认任务状态，再调整内容。', uncertain: true}; return;
  }
  if (replyPayload !== payload) { replyKey = crypto.randomUUID(); replyPayload = payload; }
  replyBusy.value = true; replyError.value = null;
  try { await api.reply(props.runId, body, replyKey); replyText.value = ''; await refreshAll(); }
  catch (e) { replyError.value = e; }
  finally { replyBusy.value = false; }
}
const {
  data: run,
  error,
  loading,
  refresh,
} = useResource((signal) => api.run(props.runId, signal));
const tab = ref("nodes"),
  tabData = ref(null),
  tabError = ref(null),
  tabLoading = ref(false);
let tabController,
  version = 0,
  timer;
async function loadTab() {
  tabController?.abort();
  const n = ++version;
  tabData.value = null;
  tabError.value = null;
  tabLoading.value = false;
  if (tab.value === "nodes") return;
  tabController = new AbortController();
  tabLoading.value = true;
  try {
    const result =
      tab.value === "events"
        ? validateList(await api.events(props.runId, tabController.signal))
        : await api.result(props.runId, tabController.signal);
    if (n === version) tabData.value = result;
  } catch (e) {
    if (n === version && e.name !== "AbortError") tabError.value = e;
  } finally {
    if (n === version) tabLoading.value = false;
  }
}
watch(tab, loadTab);
async function refreshAll() {
  await refresh();
  if (tab.value !== "nodes") loadTab();
}
onMounted(
  () =>
    (timer = setInterval(() => {
      if (
        !document.hidden &&
        !document.querySelector("details[open]") &&
        ["QUEUED", "PLANNING", "RUNNING", "RETRY_WAIT", "WAITING_APPROVAL"].includes(
          run.value?.status,
        )
      )
        refreshAll();
    }, 5000)),
);
onBeforeUnmount(() => {
  clearInterval(timer);
  version++;
  tabController?.abort();
});
function download() {
  const url = URL.createObjectURL(
    new Blob([tabData.value.content], { type: "text/markdown;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = "agent-report.md";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
</script>
<template>
  <div class="page">
    <a class="back-link" href="#/runs"
      ><Icon name="back" :size="15" />返回任务空间</a
    >
    <div v-if="loading && !run" class="loading" role="status">
      <span></span>正在读取任务…
    </div>
    <AlertBox :error="error" />
    <template v-if="run"
      ><div class="page-heading">
        <div>
          <p class="eyebrow">TASK WORKSPACE</p>
          <h1>{{ run.title }}</h1>
          <p>{{ run.goal }}</p>
        </div>
        <button class="button" :disabled="loading" @click="refreshAll">
          <Icon name="refresh" :size="17" />刷新状态
        </button>
      </div>
      <div class="run-meta">
        <div><span>当前状态</span><StatusBadge :status="run.status" /></div>
        <div>
          <span>创建时间</span><strong>{{ formatDate(run.created_at) }}</strong>
        </div>
        <div>
          <span>任务编号</span><code>{{ run.id }}</code>
        </div>
      </div>
      <div v-if="run.status === 'WAITING_APPROVAL'" class="info-strip">
        <Icon name="shield" :size="18" /><span
          >有操作等待你的确认。<a href="#/approvals" class="text-link"
            >前往审批中心</a
          ></span
        >
      </div>
      <section v-if="run.status === 'WAITING_INPUT'" class="surface clarification">
        <h2>Agent 需要你补充信息</h2>
        <p>{{ run.question }}</p>
        <form class="field" @submit.prevent="sendReply">
          <label for="agent-reply">你的回复</label>
          <textarea id="agent-reply" v-model="replyText" rows="3" maxlength="4000" required :disabled="replyBusy"></textarea>
          <AlertBox :error="replyError" />
          <button class="button primary" :disabled="replyBusy || !replyText.trim()">{{ replyBusy ? '正在提交…' : '回复并继续执行' }}</button>
        </form>
      </section>
      <div v-if="run.status === 'WAITING_REVIEW'" class="info-strip">
        <Icon name="alert" :size="18" /><span
          >写入结果需要核对，请确认外部实际状态后再决定是否继续执行。</span
        >
      </div>
      <section class="surface">
        <div class="detail-tabs">
          <button
            v-for="[key, label, icon] in [
              ['nodes', '执行节点', 'layers'],
              ['events', '事件记录', 'clock'],
              ['result', '交付结果', 'file'],
            ]"
            :key="key"
            :class="{ active: tab === key }"
            :aria-pressed="tab === key"
            @click="tab = key"
          >
            <Icon :name="icon" :size="16" />{{ label }}
          </button>
        </div>
        <div class="detail-content">
          <template v-if="tab === 'nodes'"
            ><div v-if="run.nodes?.length" class="node-grid">
              <article
                v-for="(node, i) in run.nodes"
                :key="node.id"
                class="node-card"
              >
                <div class="node-heading">
                  <span class="node-index">{{
                    String(i + 1).padStart(2, "0")
                  }}</span
                  ><StatusBadge :status="node.status" />
                </div>
                <h3>{{ node.title }}</h3>
                <p class="mono">
                  {{ node.tool_name || "Agent" }} · {{ node.id }}
                </p>
                <dl>
                  <div>
                    <dt>上游依赖</dt>
                    <dd>{{ node.dependencies.join("、") || "起始节点" }}</dd>
                  </div>
                  <div>
                    <dt>执行尝试</dt>
                    <dd>{{ node.attempt_count }} 次</dd>
                  </div>
                </dl>
                <AlertBox :error="node.error" />
                <details>
                  <summary>查看输入与输出</summary>
                  <pre>{{
                    JSON.stringify(
                      { input: node.input, output: node.output },
                      null,
                      2,
                    )
                  }}</pre>
                </details>
              </article>
            </div>
            <EmptyState
              v-else
              title="正在准备执行计划"
              description="计划生成后，执行节点和依赖关系会显示在这里。"
          /></template>
          <div v-else-if="tabLoading" class="loading" role="status">
            <span></span>正在读取记录…
          </div>
          <AlertBox v-else-if="tabError" :error="tabError" />
          <template v-else-if="tab === 'events'"
            ><div v-if="tabData?.items.length" class="timeline">
              <article
                v-for="event in tabData.items"
                :key="event.id"
                class="timeline-event"
              >
                <span class="event-marker"></span
                ><time>{{ formatDate(event.created_at) }}</time>
                <div>
                  <h3>{{ event.type }}</h3>
                  <p>{{ event.message }}</p>
                  <small v-if="event.node_id" class="mono">{{
                    event.node_id
                  }}</small>
                </div>
              </article>
              <p class="muted small-copy">
                显示最近 {{ tabData.items.length }} 条，共
                {{ tabData.total }} 条事件。
              </p>
            </div>
            <EmptyState
              v-else
              title="尚无执行事件"
              description="任务开始执行后，这里会记录每一步变化。"
              icon="clock"
          /></template>
          <template v-else-if="tab === 'result'"
            ><template v-if="tabData?.ready"
              ><div class="report-heading">
                <h2>任务交付物</h2>
                <button class="button compact" @click="download">
                  <Icon name="download" :size="16" />下载报告
                </button>
              </div>
              <pre class="report">{{ tabData.content }}</pre>
              <div v-if="tabData.sources?.length" class="sources">
                <h3>来源与证据</h3>
                <div v-for="(source, i) in tabData.sources" :key="i">
                  <a
                    v-if="safeUrl(source.url)"
                    :href="safeUrl(source.url)"
                    class="text-link"
                    target="_blank"
                    rel="noopener noreferrer"
                    >{{ source.title }}</a
                  ><span v-else>{{ source.title }}</span>
                </div>
              </div></template
            ><EmptyState
              v-else
              title="交付结果尚未生成"
              description="任务执行后，这里会展示报告与证据来源。"
              icon="file"
          /></template>
        </div></section></template
    ><button v-else-if="error" class="button" @click="refresh">重新加载</button>
  </div>
</template>
<style scoped>
.clarification{padding:24px;margin-bottom:20px}.clarification p{white-space:pre-wrap;line-height:1.7}.clarification .button{margin-top:14px;align-self:flex-start}
</style>
