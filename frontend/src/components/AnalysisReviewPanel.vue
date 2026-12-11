<script setup>
import { ref, watch } from "vue";
import { readableText } from "../employee-display";
import Icon from "./Icon.vue";
const props = defineProps({
  item: { type: Object, required: true },
  token: { type: String, required: true },
});
const emit = defineEmits(["updated"]);
const selected = ref([]),
  summary = ref(""),
  level = ref("低"),
  feedback = ref(""),
  acknowledged = ref(false);
const busy = ref(false),
  error = ref(""),
  notice = ref(""),
  comment = ref("");
let commentRequest = null;
const writeLabels = {
  not_required: "无需写回",
  pending: "等待后台写回",
  written: "已写入飞书",
  failed: "读取或核验失败",
  blocked: "写回已阻止",
  needs_confirmation: "写入结果待核验",
};
const eventLabels = {
  confirmed: "确认",
  rejected: "驳回",
  feedback: "追加反馈",
  written: "写入完成",
  blocked: "阻止写入",
  needs_confirmation: "结果待核验",
  read_failed: "读取失败",
  requeued: "重新入队",
};
const stamp = (value) =>
  new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });
watch(
  () => props.item.run_id,
  () => {
    selected.value = [];
    summary.value = "";
    feedback.value = "";
    acknowledged.value = false;
    error.value = "";
    notice.value = "";
    comment.value = "";
    commentRequest = null;
  },
  { immediate: true },
);
function choose() {
  summary.value = selected.value
    .map((i) => props.item.report.findings[i].description)
    .join("\n")
    .slice(0, 1800);
  acknowledged.value = false;
}
async function post(suffix, payload) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const response = await fetch(
      `/api/v1/feishu/project/analyses/${props.item.run_id}/${suffix}`,
      {
        method: "POST",
        cache: "no-store",
        headers: {
          Authorization: `Bearer ${props.token}`,
          "Content-Type": "application/json",
        },
        body: payload === undefined ? undefined : JSON.stringify(payload),
        signal: AbortSignal.timeout(15000),
      },
    );
    const data = await response.json();
    if (!response.ok)
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : data.detail?.message || `请求被拒绝（${response.status}）`,
      );
    notice.value =
      suffix === "feedback"
        ? "反馈已保存到工作台记录。"
        : data.reused
          ? "已复用原审核结果。"
          : "操作已保存，后台状态会自动刷新。";
    emit("updated");
    return true;
  } catch (e) {
    error.value =
      e.name === "TimeoutError"
        ? "响应超时。请刷新核对；重复提交相同内容会复用结果。"
        : e.message;
    return false;
  } finally {
    busy.value = false;
  }
}
async function decide(decision) {
  if (feedback.value.trim().length < 5) {
    error.value = "请填写至少五字的审核意见。";
    return;
  }
  if (
    decision === "confirmed" &&
    (!selected.value.length ||
      summary.value.trim().length < 5 ||
      !acknowledged.value)
  ) {
    error.value = "请选择发现、核对风险说明，并勾选确认。";
    return;
  }
  await post("review", {
    decision,
    expected_report_hash: props.item.report_hash,
    expected_task_version: props.item.task.version,
    feedback: feedback.value.trim(),
    selected_findings: decision === "confirmed" ? selected.value : [],
    summary: decision === "confirmed" ? summary.value.trim() : "",
    level: decision === "confirmed" ? level.value : "低",
  });
}
async function addFeedback() {
  const text = comment.value.trim();
  if (text.length < 2) {
    error.value = "请填写至少两个字的反馈。";
    return;
  }
  if (!commentRequest || commentRequest.text !== text)
    commentRequest = { request_id: crypto.randomUUID(), text };
  if (await post("feedback", commentRequest)) {
    comment.value = "";
    commentRequest = null;
  }
}
</script>

<template>
  <details class="ri-fold ri-review" aria-label="人工审核">
    <summary>
      <Icon name="shield" :size="17" /><strong>{{
        item.review ? "审核结果与反馈" : "审核与写回"
      }}</strong
      ><Icon class="ri-chevron" name="down" :size="15" />
    </summary>
    <template v-if="!item.review">
      <p>勾选需要登记的发现，填写审核意见。确认后会写入飞书风险表。</p>
      <label
        v-for="(finding, index) in item.report.findings"
        :key="index"
        class="ri-choice"
      >
        <input
          v-model="selected"
          type="checkbox"
          :value="index"
          :disabled="busy || item.superseded"
          @change="choose"
        />{{ readableText(finding.description) }}
      </label>
      <label
        >风险说明<textarea
          v-model="summary"
          rows="3"
          maxlength="1800"
          :disabled="busy || item.superseded"
          @input="acknowledged = false"
          placeholder="先选择发现，再核对或编辑写入风险表的说明"
        ></textarea>
      </label>
      <label
        >风险等级
        <select
          v-model="level"
          :disabled="busy || item.superseded"
          @change="acknowledged = false"
        >
          <option>低</option>
          <option>中</option>
          <option>高</option>
        </select></label
      >
      <label
        >审核意见（确认或驳回均必填）<textarea
          v-model="feedback"
          rows="2"
          maxlength="1500"
          :disabled="busy"
          placeholder="说明依据、判断或驳回原因"
        ></textarea>
      </label>
      <label class="ri-choice"
        ><input
          v-model="acknowledged"
          type="checkbox"
          :disabled="busy || item.superseded"
        />我已核对证据和说明，同意写入飞书风险表</label
      >
      <div class="ri-actions">
        <button
          :disabled="
            busy || item.superseded || !acknowledged || !selected.length
          "
          class="ri-primary"
          @click="decide('confirmed')"
        >
          确认并写回飞书</button
        ><button :disabled="busy" @click="decide('rejected')">
          驳回并记录理由
        </button>
      </div>
      <p v-if="item.superseded">历史分析不能确认写回，可驳回归档。</p>
    </template>
    <template v-else>
      <p class="ri-decision">
        {{ item.review.decision === "confirmed" ? "已确认" : "已驳回" }} ·
        {{ writeLabels[item.review.write_state] }}
      </p>
      <p>审核意见：{{ item.review.feedback }}</p>
      <details v-if="item.review.risk_key">
        <summary>风险来源标识</summary>
        <p>{{ item.review.risk_key }}</p>
      </details>
      <p v-if="item.review.risk_fields">
        风险说明：{{ item.review.risk_fields["风险说明"] }} · 等级：{{
          item.review.risk_fields["风险等级"]
        }}
      </p>
      <p v-if="item.review.error_message" class="ri-problem">
        {{ item.review.error_message }}（{{ item.review.error_code }}）
      </p>
      <p v-if="item.review.write_state === 'pending'">
        关闭网页后仍由 Worker 处理；若当前正在分析，写回会在下一次轮询执行。
      </p>
      <a
        v-if="item.review.risk_url"
        :href="item.review.risk_url"
        target="_blank"
        rel="noopener noreferrer"
        >查看飞书风险记录 ↗</a
      >
      <button
        v-if="
          ['failed', 'needs_confirmation'].includes(item.review.write_state)
        "
        :disabled="busy"
        @click="post('writeback/retry')"
      >
        {{
          item.review.write_state === "needs_confirmation"
            ? "仅核验飞书已有结果"
            : "恢复写回处理"
        }}
      </button>
      <label
        >追加反馈<textarea
          v-model="comment"
          rows="2"
          maxlength="1500"
          :disabled="busy"
          placeholder="保存补充判断、处理进展或更正说明"
        ></textarea>
      </label>
      <p>
        追加反馈保存在工作台；飞书“人工反馈”保留最初审核意见，后续反馈不会自动覆盖它。
      </p>
      <button :disabled="busy" @click="addFeedback">保存反馈</button>
      <details>
        <summary>操作记录（{{ item.review.events.length }}）</summary>
        <ol>
          <li v-for="event in item.review.events" :key="event.id">
            {{ stamp(event.created_at) }} ·
            {{ eventLabels[event.kind] || event.kind }} ·
            {{ event.actor === "local_operator" ? "本地管理者" : "后台系统" }}
            <p>
              {{
                event.detail.feedback ||
                event.detail.text ||
                event.detail.message ||
                event.detail.record_id ||
                event.detail.code ||
                (event.detail.reconcile_only ? "只核验，不重新发送" : "")
              }}
            </p>
          </li>
        </ol>
      </details>
    </template>
    <p v-if="error" class="ri-problem" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
  </details>
</template>
