<script setup>
import { ref, nextTick } from "vue";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
import { api, ApiError } from "../../api.js";
import { draft, pendingCreate } from "../state.js";
import { buildCreateRun } from "../task-input.js";
const emit = defineEmits(["created"]);
const expanded = ref(false),
  error = ref(null),
  submitting = ref(false),
  goalField = ref(null);
const suggestions = [
  {
    icon: "search",
    title: "分析一个问题",
    desc: "厘清背景，找到解决思路",
    goal: "帮我分析接下来描述的问题，先明确目标和限制，再给出解决思路；如果缺少关键信息，请先向我询问。",
  },
  {
    icon: "file",
    title: "整理已有信息",
    desc: "提炼重点，保留信息来源",
    goal: "帮我整理我提供的信息，提炼重点、标出矛盾与缺口，并保留来源。如果还没有材料，请先询问我要整理什么。",
  },
  {
    icon: "layers",
    title: "推进一个目标",
    desc: "拆解步骤，按需调用工具",
    goal: "帮我把目标拆成可执行步骤，根据需要选择已授权工具；关键信息不足时先询问，外部写入操作先让我确认。",
  },
];
async function choose(item) {
  draft.goal = item.goal;
  if (!draft.title) draft.title = item.title;
  await nextTick();
  goalField.value?.focus();
}
async function submit() {
  if (submitting.value) return;
  error.value = null;
  let body;
  try {
    body = buildCreateRun(draft);
  } catch (e) {
    error.value = e;
    goalField.value?.focus();
    return;
  }
  const payload = JSON.stringify(body);
  if (pendingCreate.uncertain && pendingCreate.payload !== payload) {
    error.value = new ApiError(
      "上次提交结果尚未确认，请先查看任务空间。确认没有创建后再开始新任务。",
      { uncertain: true },
    );
    return;
  }
  if (!pendingCreate.key || pendingCreate.payload !== payload) {
    pendingCreate.key = crypto.randomUUID();
    pendingCreate.payload = payload;
  }
  submitting.value = true;
  try {
    const result = await api.createRun(body, pendingCreate.key);
    if (!result.id)
      throw new ApiError("接口未返回任务编号，请先在任务空间核对。", {
        uncertain: true,
      });
    pendingCreate.key = "";
    pendingCreate.payload = "";
    pendingCreate.uncertain = false;
    Object.keys(draft).forEach((k) => (draft[k] = ""));
    emit("created");
    location.hash = `#/runs/${encodeURIComponent(result.id)}`;
  } catch (e) {
    pendingCreate.uncertain = !!e.uncertain;
    error.value = e;
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="home-view">
    <div class="welcome">
      <div class="hero-emblem" aria-hidden="true">
        <span class="emblem-orbit"></span><Icon name="layers" :size="43" /><span
          class="emblem-star"
          ><Icon name="spark" :size="15"
        /></span>
      </div>
      <p class="eyebrow">YOUR IDEAS. IN MOTION.</p>
      <h1>把想法，变成<span>下一步。</span></h1>
      <p class="welcome-subtitle">
        说出你的目标，让 Agent 规划、执行，并交付可追溯的结果。
      </p>
      <div class="suggestion-grid">
        <button
          v-for="item in suggestions"
          :key="item.title"
          class="suggestion"
          @click="choose(item)"
        >
          <span class="suggestion-icon"
            ><Icon :name="item.icon" :size="21" /></span
          ><strong>{{ item.title }}</strong
          ><span>{{ item.desc }}</span>
        </button>
      </div>
    </div>
    <div class="composer-area">
      <div class="composer-caption">
        <span><span class="tiny-spark">✦</span> 从一个清晰的目标开始</span
        ><span>执行过程，始终可见</span>
      </div>
      <form class="composer" @submit.prevent="submit" novalidate>
        <label class="sr-only" for="goal">任务目标</label
        ><textarea
          ref="goalField"
          id="goal"
          v-model="draft.goal"
          maxlength="4000"
          :disabled="submitting"
          placeholder="告诉我你想完成什么，也可以直接描述问题…"
          @keydown.ctrl.enter.prevent="submit"
          @keydown.meta.enter.prevent="submit"
        ></textarea>
        <div v-if="expanded" class="scope-fields">
          <div class="field">
            <label for="task-title"
              >任务名称 <span class="muted">可选</span></label
            ><input
              id="task-title"
              v-model="draft.title"
              maxlength="120"
              :disabled="submitting"
              placeholder="留空时根据目标生成"
            />
          </div>
        </div>
        <div class="composer-toolbar">
          <div class="composer-options">
            <button
              type="button"
              class="scope-toggle"
              :class="{ selected: expanded }"
              :aria-expanded="expanded"
              @click="expanded = !expanded"
            >
              <Icon name="settings" :size="17" /><span>任务选项</span
              ><Icon name="down" :size="13" /></button
            ><span class="model-tag"
              ><span class="qwen-mark">Q</span>千问<span class="muted"
                >· 后端配置</span
              ></span
            >
          </div>
          <button class="submit-task" type="submit" :disabled="submitting">
            <Icon :name="submitting ? 'clock' : 'spark'" :size="17" />{{
              submitting ? "正在提交" : "开始任务"
            }}
          </button>
        </div>
      </form>
      <AlertBox :error="error" />
      <div class="composer-footnote">
        <span><Icon name="shield" :size="13" />外部写入需人工确认</span
        ><span>Ctrl / ⌘ + Enter 提交</span>
      </div>
    </div>
    <div class="home-footer">少一点重复操作，多一点专注。</div>
  </div>
</template>
