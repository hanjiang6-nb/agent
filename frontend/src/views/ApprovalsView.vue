<script setup>
import { reactive, ref } from "vue";
import { api, ApiError } from "../../api.js";
import { useResource } from "../composables/useResource.js";
import { validateList, runHref } from "../format.js";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
import EmptyState from "../components/EmptyState.vue";
import StatusBadge from "../components/StatusBadge.vue";
const { data, error, loading, refresh } = useResource(async (signal) =>
  validateList(await api.approvals(signal)),
);
const forms = reactive({}),
  notice = ref("");
function formFor(id) {
  return (
    forms[id] ||
    (forms[id] = {
      confirmed: false,
      reason: "",
      busy: false,
      error: null,
      key: "",
      payload: "",
      uncertain: false,
    })
  );
}
async function decide(approval, decision) {
  const f = formFor(approval.id);
  if (f.busy) return;
  f.error = null;
  if (decision === "APPROVED" && !f.confirmed) {
    f.error = new ApiError("请先核对操作内容并勾选确认。");
    return;
  }
  if (decision === "REJECTED" && !f.reason.trim()) {
    f.error = new ApiError("请填写拒绝原因。");
    return;
  }
  const body = {
      decision,
      reason: f.reason.trim(),
      expected_version: approval.version,
      payload_hash: approval.payload_hash,
    },
    payload = JSON.stringify(body);
  if (f.uncertain && f.payload !== payload) {
    f.error = new ApiError(
      "上次审批结果未知，请先刷新核对，不能直接变更决定。",
      { uncertain: true },
    );
    return;
  }
  if (!f.key || f.payload !== payload) {
    f.key = crypto.randomUUID();
    f.payload = payload;
  }
  f.busy = true;
  try {
    await api.decide(approval.id, body, f.key);
    notice.value =
      decision === "APPROVED"
        ? "批准决定已保存。实际执行结果请在任务详情中查看。"
        : "拒绝决定已保存。";
    delete forms[approval.id];
    await refresh();
  } catch (e) {
    f.error = e;
    f.uncertain = !!e.uncertain;
  } finally {
    f.busy = false;
  }
}
</script>
<template>
  <div class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">HUMAN IN THE LOOP</p>
        <h1>关键一步，由你决定。</h1>
        <p>核对操作内容，确认后再允许 Agent 执行写入。</p>
      </div>
      <button class="button" @click="refresh">
        <Icon name="refresh" :size="17" />刷新审批
      </button>
    </div>
    <div class="info-strip">
      <Icon name="shield" :size="19" /><span
        >审批绑定当前内容和版本。操作发生变化时，需要重新确认。</span
      >
    </div>
    <div v-if="notice" class="info-strip" role="status">
      <Icon name="check" :size="18" />{{ notice }}
    </div>
    <div v-if="loading" class="loading" role="status">
      <span></span>正在读取审批…
    </div>
    <template v-else-if="error"
      ><AlertBox :error="error" />
      <section class="surface">
        <EmptyState
          title="暂时无法读取审批"
          description="连接后端后，这里会显示实际需要你确认的操作。"
          icon="shield"
          ><button class="button" @click="refresh">重新加载</button></EmptyState
        >
      </section></template
    >
    <div v-else-if="data?.items.length" class="approval-list">
      <article
        v-for="a in data.items"
        :key="`${a.id}:${a.version}`"
        class="surface approval-card"
      >
        <div class="approval-heading">
          <div>
            <h2>{{ a.title }}</h2>
            <p>
              来自任务：<a class="text-link" :href="runHref(a.run_id)">{{
                a.run_title
              }}</a>
            </p>
          </div>
          <StatusBadge :status="a.status" />
        </div>
        <div class="approval-meta">
          <span
            >工具 <code>{{ a.tool_name }}</code></span
          ><span>目标 {{ a.target }}</span
          ><span>版本 {{ a.version }}</span>
        </div>
        <pre>{{ JSON.stringify(a.payload, null, 2) }}</pre>
        <label class="check-label"
          ><input
            v-model="formFor(a.id).confirmed"
            type="checkbox"
            :disabled="formFor(a.id).busy"
          />我已核对操作对象与内容，同意执行当前版本。</label
        >
        <div class="field">
          <label :for="`reason-${a.id}`"
            >审批备注 <span class="muted">拒绝时必填</span></label
          ><textarea
            :id="`reason-${a.id}`"
            v-model="formFor(a.id).reason"
            maxlength="500"
            rows="2"
            :disabled="formFor(a.id).busy"
            placeholder="填写需要记录的说明"
          ></textarea>
        </div>
        <AlertBox :error="formFor(a.id).error" />
        <div class="approval-actions">
          <button
            class="button danger"
            :disabled="formFor(a.id).busy"
            @click="decide(a, 'REJECTED')"
          >
            拒绝操作</button
          ><button
            class="button primary"
            :disabled="formFor(a.id).busy"
            @click="decide(a, 'APPROVED')"
          >
            <Icon name="check" :size="17" />批准本次操作
          </button>
        </div>
      </article>
    </div>
    <section v-else class="surface">
      <EmptyState
        title="当前没有待审批操作"
        description="当 Agent 准备保存笔记时，会在这里请求你的确认。"
        icon="shield"
      />
    </section>
  </div>
</template>
