<script setup>
import { ref, watch, onBeforeUnmount } from "vue";
import { contributionRoles, useDisplayNames } from "../employee-display";
const props = defineProps({ token: { type: String, required: true } });
const { chatName } = useDisplayNames();
const items = ref([]),
  error = ref(""),
  notice = ref(""),
  editing = ref(null),
  busy = ref(false);
const filter = ref("open");
const syncNames = {
  synced: "飞书已核验同步",
  pending: "等待同步到飞书",
  queued: "同步已排队",
  conflict: "两边修改冲突，需先处理",
  needs_confirmation: "飞书结果待核验",
  source_retracted: "来源已撤回",
  remote_deleted: "飞书记录已删除",
};
let generation = 0;
async function refresh() {
  if (!props.token) return;
  const current = ++generation;
  try {
    const r = await fetch("/api/v1/feishu/project/task-workflows", {
      cache: "no-store",
      headers: { Authorization: "Bearer " + props.token },
      signal: AbortSignal.timeout(10000),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail?.message || "任务读取失败");
    if (current === generation) items.value = data.items;
  } catch (e) {
    if (current === generation) error.value = e.message;
  }
}
function start(item, action) {
  const w = item.workflow;
  editing.value = {
    id: item.id,
    title: item.title,
    action,
    label: w.action_labels[action],
    request_id: crypto.randomUUID(),
    expected_revision: w.revision,
    source_hash: w.source_hash,
    table_version: w.table_version,
    goal: action === "confirm_goal" ? w.goal_review.proposed_goal : null,
    catalog_hash: action === "confirm_new_record" ? w.catalog_review : null,
    owner: w.owner || w.delegation?.person?.name || "",
    due_date: w.due_date || "",
    progress: ["planned", "in_progress", "blocked"].includes(w.state)
      ? w.state
      : "in_progress",
    completion: "",
    reason: "",
  };
  error.value = "";
  notice.value = "";
}
async function submit() {
  busy.value = true;
  const e = editing.value;
  const payload = {
    request_id: e.request_id,
    expected_revision: e.expected_revision,
    source_hash: e.source_hash,
    table_version: e.table_version,
    action: e.action,
    reason: e.reason,
  };
  if (e.action === "update_plan")
    Object.assign(payload, { owner: e.owner, due_date: e.due_date });
  if (e.action === "confirm_assignment") payload.owner = e.owner;
  if (e.action === "confirm_goal") payload.goal = e.goal;
  if (e.action === "confirm_new_record") payload.catalog_hash = e.catalog_hash;
  if (e.action === "confirm_progress") payload.progress = e.progress;
  if (e.action === "submit_completion") payload.completion = e.completion;
  try {
    const r = await fetch(
      `/api/v1/feishu/project/oral-tasks/${e.id}/decisions`,
      {
        method: "POST",
        headers: {
          Authorization: "Bearer " + props.token,
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(15000),
      },
    );
    const d = await r.json();
    if (!r.ok) {
      // 已知拒绝可修改后重新提交；网络结果未知时保留请求标识，用于安全重试。
      e.request_id = crypto.randomUUID();
      throw new Error(
        d.detail?.message || (r.status === 422 ? "请检查填写格式" : "提交失败"),
      );
    }
    editing.value = null;
    notice.value = e.action === "confirm_goal"
      ? "目标确认已保存。可在同步状态中查看本次变更是否已写入飞书。"
      : "处理决定已保存。可在同步状态中查看飞书核验结果。";
    error.value = "";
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
    items.value = [];
    editing.value = null;
    error.value = "";
    refresh();
  },
  { immediate: true },
);
const timer = setInterval(refresh, 5000);
onBeforeUnmount(() => {
  ++generation;
  clearInterval(timer);
});
const matches = (item) =>
  filter.value === "all" ||
  (item.active && !["completed", "cancelled"].includes(item.workflow.state));
function correctionLink(item) {
  return "#conversations?" + new URLSearchParams({ chat: item.chat_id, topic: item.topic_id });
}
function syncLabel(item) {
  if (item.workflow.sync_blocked_by_review) {
    return "暂停同步 · 等待核实";
  }
  return syncNames[item.sync_state] || item.sync_state;
}
</script>

<template>
  <section class="conversations" aria-label="任务跟进与验收">
    <div class="section-title">
      <h2>任务跟进与验收</h2>
      <span class="subtle">从群里的交代，到可核验的交付</span>
    </div>
    <p>任务识别 → 明确负责人和期限 → 执行跟进 → 提交完成 → 验收通过或退回</p>
    <div class="filter-bar">
      <button @click="filter = 'open'" :aria-pressed="filter === 'open'">
        待跟进</button
      ><button @click="filter = 'all'" :aria-pressed="filter === 'all'">
        全部及已关闭
      </button>
    </div>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="!items.some(matches)" class="empty-state">
      当前没有{{
        filter === "open" ? "待跟进的" : ""
      }}口头任务。群会话完成整理后会出现在这里。
    </p>
    <article v-for="item in items.filter(matches)" :key="item.id">
      <header>
        <strong>{{ item.workflow.goal_review?.registered_title || item.title }}</strong><span>{{ item.workflow.label }}</span>
      </header>
      <p class="subtle">
        {{ chatName(item.chat_id) }} ·
        {{ syncLabel(item) }}
      </p>
      <section v-if="item.workflow.catalog_review" class="goal-review">
        <h3>核对飞书表中是否已有这项工作</h3>
        <p>助理检索了相关任务，尚未确认是否需要新建。请查看完整任务表；若已有记录，在原话题补充任务编号。</p>
        <a v-if="item.topic_id" :href="correctionLink(item)">去原话题补充依据</a>
      </section>
      <section v-if="item.workflow.goal_review" class="goal-review">
        <h3>核实任务目标</h3>
        <dl>
          <dt>飞书表中任务名</dt>
          <dd>{{ item.workflow.goal_review.registered_title || "尚无可核实的表格名称" }}</dd>
          <template v-if="item.workflow.goal_review.previously_confirmed">
            <dt>上次确认的目标</dt>
            <dd>{{ item.workflow.goal_review.previously_confirmed }}</dd>
          </template>
          <dt>本轮待核实的解释</dt>
          <dd>{{ item.workflow.goal_review.proposed_goal }}</dd>
        </dl>
        <div v-for="(source, i) in item.workflow.goal_review.evidence" :key="i">
          <small>{{ contributionRoles[source.role] || "群内原话" }}</small>
          <blockquote>{{ source.quote }}</blockquote>
        </div>
        <p v-if="!item.workflow.goal_review.evidence?.length">当前没有可展示的原话，请在原会话核对。</p>
        <p v-if="item.workflow.sync_blocked_by_review">目标仍需核实，相关写入已暂停。确认负责人或进展只更新对应事项。</p>
        <a v-if="item.topic_id" :href="correctionLink(item)">解释有误，去原话题纠正理解</a>
      </section>
      <p v-else>{{ item.workflow.confirmed_goal || item.goal }}</p>
      <p>
        负责人：<strong>{{ item.workflow.owner || "待明确" }}</strong> ·
        截止日期：<strong>{{ item.workflow.due_date || "待明确" }}</strong
        ><span v-if="item.workflow.overdue" class="error">（已逾期）</span>
      </p>
      <p>下一步：{{ item.workflow.next_action }}</p>
      <div
        v-for="delivery in item.bot_dispatches || []"
        :key="delivery.message_id || delivery.receiver"
        class="assignment-plan"
      >
        <strong>机器人任务投递 · {{ delivery.receiver }}</strong>
        <p>{{ delivery.label }}</p>
        <p class="subtle">
          尚未确认接单或完成；发送成功不会自动更新任务为已完成。
        </p>
        <p v-if="delivery.error_code" class="error">
          核验异常：{{ delivery.error_code }}
        </p>
      </div>
      <div v-if="item.workflow.delegation" class="assignment-plan">
        <strong>助理的分派方案</strong>
        <p>
          {{ item.workflow.delegation.person?.name || "负责人尚未唯一确定" }} ·
          {{
            item.workflow.delegation.strategy === "responsibility"
              ? "依据持续职责"
              : item.workflow.delegation.strategy === "explicit"
                ? "依据本次明确指派"
                : "需要补充信息"
          }}
        </p>
        <p>{{ item.workflow.delegation.reason }}</p>
        <blockquote v-if="item.workflow.delegation.evidence">
          {{ item.workflow.delegation.evidence.quote }}
        </blockquote>
        <template v-if="item.workflow.publication_pending">
          <p>待确认后发布：本任务还没有写入飞书任务表。</p>
          <p
            v-for="reason in item.workflow.delegation.blockers"
            :key="reason"
            class="subtle"
          >
            {{ reason }}
          </p>
          <p>请使用“补全 / 调整计划”确认负责人和期限。<template v-if="item.workflow.goal_review">目标还需单独核实。</template></p>
        </template>
        <p
          v-else-if="item.workflow.delegation.status !== 'ready'"
          class="subtle"
        >
          当前方案尚不具备自动派单条件；已登记的原始任务记录继续保留。
        </p>
      </div>
      <p v-if="item.workflow.proposal.assignee" class="subtle">
        分派依据：“{{ item.workflow.proposal.assignee.evidence.quote }}”。
        这里记录的是原文责任主体，不代表已启动机器人执行。
      </p>
      <p v-if="item.workflow.gaps.length" class="subtle">
        {{ item.workflow.gaps.join("；") }}。系统不会猜测补齐。
      </p>
      <p v-for="issue in item.workflow.issues" :key="issue" class="error">
        {{ issue }}
      </p>
      <blockquote v-if="item.workflow.completion">
        已提交的交付结果：{{ item.workflow.completion }}
      </blockquote>
      <p v-if="item.workflow.state === 'awaiting_acceptance'">
        报告完成尚未代表验收通过。请核对交付结果后选择通过或退回。
      </p>
      <div class="filter-bar">
        <button
          v-for="action in item.workflow.actions"
          :key="action"
          :disabled="busy"
          @click="start(item, action)"
        >
          {{ item.workflow.action_labels[action] }}
        </button>
      </div>
      <details>
        <summary>查看模型提取依据</summary>
        <pre class="workflow-evidence">{{
          JSON.stringify(item.workflow.proposal, null, 2)
        }}</pre>
      </details>
      <details>
        <summary>处理记录（{{ item.history.length }}）</summary>
        <div v-for="event in item.history" :key="event.revision">
          <p>
            <strong>{{ event.action }}</strong> · {{ event.actor }} ·
            {{
              new Date(event.created_at).toLocaleString("zh-CN", {
                timeZone: "Asia/Shanghai",
              })
            }}
          </p>
          <p>{{ event.reason }}</p>
        </div>
      </details>
      <details>
        <summary>飞书当前记录</summary>
        <p>
          负责人：{{ item.table_fields["负责人"] || "未填写" }} · 状态：{{
            item.table_fields["状态"] || "未填写"
          }}
        </p>
        <p>
          截止日期：{{
            item.table_fields["截止日期"]
              ? new Date(item.table_fields["截止日期"]).toLocaleDateString(
                  "zh-CN",
                  { timeZone: "Asia/Shanghai" },
                )
              : "未填写"
          }}
        </p>
      </details>
      <form
        v-if="editing?.id === item.id"
        @submit.prevent="submit"
        aria-label="任务处理表单"
      >
        <h3>{{ editing.label }}：{{ editing.title }}</h3>
        <template v-if="editing.action === 'confirm_goal'">
          <p>你将确认以下完整目标</p>
          <blockquote>{{ editing.goal }}</blockquote>
          <p v-if="editing.source_hash !== item.workflow.source_hash || editing.expected_revision !== item.workflow.revision" role="alert" class="error">任务已有新版本，请取消并重新查看当前解释。</p>
        </template>
        <label v-if="editing.action === 'confirm_assignment'"
          >已确认的负责人<input
            v-model="editing.owner"
            maxlength="100"
            required
        /></label>
        <template v-if="editing.action === 'update_plan'"
          ><label
            >负责人（已明确分派的称呼）<input
              v-model="editing.owner"
              maxlength="100"
              required /></label
          ><label
            >截止日期（北京时间）<input
              v-model="editing.due_date"
              type="date"
              required /></label
        ></template>
        <label v-if="editing.action === 'confirm_progress'"
          >核实后的执行状态<select v-model="editing.progress">
            <option value="planned">待开始</option>
            <option value="in_progress">进行中</option>
            <option value="blocked">受阻</option>
          </select></label
        >
        <label v-if="editing.action === 'submit_completion'"
          >交付结果或产物地址<textarea
            v-model="editing.completion"
            minlength="5"
            maxlength="2000"
            required
          />
        </label>
        <label
          >处理依据<textarea
            v-model="editing.reason"
            minlength="5"
            maxlength="1000"
            required
            placeholder="说明核实依据、验收结论或需要返工的内容"
          />
        </label>
        <p v-if="['accept', 'cancel'].includes(editing.action)">
          此操作会改变任务业务状态，并在核验后同步至飞书测试群。
        </p>
        <button :disabled="busy || (editing.action === 'confirm_goal' && (editing.source_hash !== item.workflow.source_hash || editing.expected_revision !== item.workflow.revision))">
          {{ busy ? "正在保存…" : "保存处理决定" }}</button><button
          type="button"
          @click="editing = null"
          :disabled="busy"
        >
          取消
        </button>
      </form>
    </article>
  </section>
</template>
<style scoped>
input {
  display: block;
  width: 100%;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  box-sizing: border-box;
  font: inherit;
}
.workflow-evidence {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 13px;
}
.goal-review { border-left: 3px solid var(--accent); padding: 4px 16px; margin: 16px 0; background: var(--surface-raised); }
.goal-review dt { font-weight: 600; margin-top: 8px; }
.goal-review dd { margin-left: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
