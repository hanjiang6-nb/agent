<script setup>
import { ref, watch, onBeforeUnmount } from "vue";
import { useDisplayNames } from "../employee-display";
const props = defineProps({ token: { type: String, required: true } });
const { chatName } = useDisplayNames();
const items = ref([]),
  error = ref("");
const roster = ref({ groups: {}, members: {}, bots: {} });
const receiverGroups = ref([]),
  saving = ref(false);
async function registerReceiver(chat, candidate, enabled = true, revision = 0) {
  saving.value = true;
  try {
    const response = await fetch(
      `/api/v1/feishu/project/chats/${encodeURIComponent(chat)}/bot-receivers/${encodeURIComponent(candidate.id)}`,
      {
        method: "PUT",
        headers: {
          Authorization: "Bearer " + props.token,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          expected_revision: revision,
          enabled,
          evidence_message_id: candidate.message_id,
          reason: enabled
            ? "工作台操作员确认该真实 @ 身份为本项目任务接收机器人，允许群内派单"
            : "工作台操作员停用该机器人任务接收",
        }),
      },
    );
    const data = await response.json();
    if (!response.ok)
      throw new Error(data.detail?.message || data.detail || "接收方登记失败");
    await refresh();
  } catch (e) {
    error.value = e.message;
  } finally {
    saving.value = false;
  }
}
let generation = 0;
async function refresh() {
  const current = ++generation;
  if (!props.token) return;
  try {
    const response = await fetch("/api/v1/feishu/project/responsibilities", {
      cache: "no-store",
      headers: { Authorization: "Bearer " + props.token },
      signal: AbortSignal.timeout(15000),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail?.message || "职责读取失败");
    if (current === generation) {
      items.value = data.items;
      error.value = "";
    }
    const directoryResponse = await fetch("/api/v1/feishu/directory", {
      cache: "no-store",
      headers: { Authorization: "Bearer " + props.token },
      signal: AbortSignal.timeout(15000),
    });
    if (!directoryResponse.ok) throw new Error("群成员清单暂不可用");
    const directory = await directoryResponse.json();
    if (current === generation) roster.value = directory;
    const receiversResponse = await fetch(
      "/api/v1/feishu/project/bot-receivers",
      {
        cache: "no-store",
        headers: { Authorization: "Bearer " + props.token },
        signal: AbortSignal.timeout(15000),
      },
    );
    const receivers = await receiversResponse.json();
    if (!receiversResponse.ok) throw new Error("机器人接收登记暂不可用");
    if (current === generation) receiverGroups.value = receivers.items;
  } catch (e) {
    if (current === generation) error.value = e.message;
  }
}
watch(
  () => props.token,
  () => {
    items.value = [];
    roster.value = { groups: {}, members: {}, bots: {} };
    receiverGroups.value = [];
    refresh();
  },
  { immediate: true },
);
const timer = setInterval(refresh, 10000);
onBeforeUnmount(() => {
  ++generation;
  clearInterval(timer);
});
</script>

<template>
  <section class="conversations" aria-label="职责记忆与分派依据">
    <div class="section-title">
      <div>
        <h2>项目组：谁负责什么</h2>
        <p>
          一个飞书群对应一个项目组。先识别团队成员和职责，再为具体任务匹配执行者。
        </p>
      </div>
      <button @click="refresh">刷新职责</button>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <article
      v-for="(group, chat) in roster.groups"
      :key="chat"
      class="topic-card"
    >
      <header>
        <strong>{{ chatName(chat) }} · 项目组成员清单</strong>
      </header>
      <p>{{ group.human_count }} 位真人 · {{ group.bot_count }} 个机器人</p>
      <p v-for="(name, id) in roster.members[chat]" :key="id">
        真人：{{ name }}{{ id === group.owner_id ? "（群主）" : "" }}
      </p>
      <p v-for="bot in roster.bots[chat] || []" :key="bot.id">
        机器人：{{ bot.name }}（{{
          bot.transport === "group_mention"
            ? "已登记群内派单，接单需回执"
            : "当前应用身份"
        }}）
      </p>
      <p v-if="group.unknown_bots" class="subtle">
        另有 {{ group.unknown_bots }} 个机器人未取得身份。Agent
        会看到这个缺口，不会把它当作真人或虚构账号。
      </p>
      <p v-if="!group.members_complete" class="error">
        真人名单不完整，暂不能通过人数排除法确定负责人。
      </p>
    </article>
    <article
      v-for="group in receiverGroups"
      :key="'receivers-' + group.chat_id"
      class="topic-card"
    >
      <strong>{{ chatName(group.chat_id) }} · 机器人任务接收</strong>
      <p class="subtle">
        从飞书结构化身份数据登记接收方。真实 @
        是身份来源之一；机器人不必先发言。群消息投递不代表对方已经接单。
      </p>
      <div v-for="registration in group.registrations" :key="registration.id">
        <p>
          {{ registration.name }} ·
          {{ registration.enabled ? "允许群内派单" : "已停用" }}
        </p>
        <button
          :disabled="saving"
          @click="
            registerReceiver(
              group.chat_id,
              registration,
              !registration.enabled,
              registration.revision,
            )
          "
        >
          {{ registration.enabled ? "停用接收" : "启用接收" }}
        </button>
      </div>
      <div
        v-for="candidate in group.candidates.filter(
          (c) =>
            !group.registrations.some((r) => r.id === c.id) &&
            !roster.members[group.chat_id]?.[c.id] &&
            !roster.bots[group.chat_id]?.some((b) => b.id === c.id),
        )"
        :key="candidate.id"
      >
        <p>待确认身份：{{ candidate.name }}</p>
        <blockquote>{{ candidate.source_text }}</blockquote>
        <button
          :disabled="saving"
          @click="registerReceiver(group.chat_id, candidate)"
        >
          确认为任务接收机器人
        </button>
      </div>
      <p
        v-if="!group.candidates.length && !group.registrations.length"
        class="subtle"
      >
        当前尚无可登记的身份来源，不能凭名字生成接收账号。
      </p>
    </article>
    <p v-if="!items.length" class="empty-state">
      尚未整理出持续分工。群里的具体待办在“任务跟进”中查看。
    </p>
    <article v-for="item in items" :key="item.id" class="topic-card">
      <header>
        <strong>{{ item.work_type }}</strong><span>{{
          !item.current
            ? "已替换或撤销"
            : item.status === "eligible"
              ? "身份已定位"
              : "待澄清或确认"
        }}</span>
      </header>
      <p>
        责任主体：<strong>{{ item.person?.name || item.subject }}</strong>
      </p>
      <p class="subtle">适用范围：{{ chatName(item.chat_id) }} · 当前项目</p>
      <blockquote>{{ item.evidence.quote }}</blockquote>
      <p>{{ item.reason }}</p>
      <p v-if="item.delivery">
        职责通知：{{
          item.delivery.status === "sent_awaiting_receipt"
            ? "群消息与 @ 已核验，等待智能伙伴回复"
            : "等待投递或核验"
        }}。这不代表具体任务已接单。
      </p>
      <p v-if="item.source_problem" class="error">
        {{ item.source_problem }}；当前展示的是最近一次已整理记录。
      </p>
      <p v-if="item.current && !item.person">
        请在群里明确具体成员；如果交给数字员工，需要先注册它实际可执行的能力。
      </p>
      <details>
        <summary>查看来源与版本</summary>
        <p>职责版本：{{ item.revision }}</p>
        <p>原始消息：{{ item.evidence.message_id }}</p>
      </details>
    </article>
  </section>
</template>
