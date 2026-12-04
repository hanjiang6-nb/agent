<script setup>
import { ref, watch } from "vue";
import { api } from "../../api.js";
import { useResource } from "../composables/useResource.js";
import { validateList, formatDate, runHref } from "../format.js";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
import EmptyState from "../components/EmptyState.vue";
import StatusBadge from "../components/StatusBadge.vue";
const status = ref(""),
  search = ref(""),
  query = ref(""),
  offset = ref(0);
const { data, error, loading, refresh } = useResource(async (signal) =>
  validateList(
    await api.runs(
      { status: status.value, q: query.value, limit: 20, offset: offset.value },
      signal,
    ),
  ),
);
const filters = [
  ["", "全部"],
  ["RUNNING", "执行中"],
  ["WAITING_APPROVAL", "待审批"],
  ["WAITING_INPUT", "待补充"],
  ["SUCCEEDED", "已完成"],
  ["FAILED", "失败"],
];
const stats = [
  ["total", "全部任务", "layers"],
  ["running", "正在执行", "clock"],
  ["waiting_approval", "等待审批", "shield"],
  ["succeeded", "已完成", "check"],
];
watch([status, query], () => {
  if (offset.value) offset.value = 0;
  else refresh();
});
watch(offset, refresh);
</script>
<template>
  <div class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">WORK IN PROGRESS</p>
        <h1>每个目标，都有迹可循。</h1>
        <p>从执行计划到最终交付，在这里掌握任务进展。</p>
      </div>
      <a class="button primary" href="#/new"
        ><Icon name="plus" :size="17" />新建任务</a
      >
    </div>
    <div class="stat-grid">
      <div v-for="[key, label, icon] in stats" :key="key" class="stat">
        <div>
          <span>{{ label }}</span
          ><Icon :name="icon" :size="18" />
        </div>
        <strong>{{
          !error && Number.isInteger(data?.summary?.[key])
            ? data.summary[key]
            : "—"
        }}</strong
        ><small>{{ error ? "等待服务连接" : "当前账号可见任务" }}</small>
      </div>
    </div>
    <section class="surface">
      <div class="list-toolbar">
        <div class="filter-tabs" aria-label="筛选任务状态">
          <button
            v-for="[key, label] in filters"
            :key="key"
            :class="{ active: status === key }"
            :aria-pressed="status === key"
            @click="status = key"
          >
            {{ label }}
          </button>
        </div>
        <form class="search-field" @submit.prevent="query = search.trim()">
          <Icon name="search" :size="16" /><input
            v-model="search"
            aria-label="搜索任务"
            placeholder="搜索任务名称"
            maxlength="200"
          /><button type="submit" class="text-button">搜索</button>
        </form>
        <button class="icon-button" aria-label="刷新任务列表" @click="refresh">
          <Icon name="refresh" :size="17" />
        </button>
      </div>
      <div v-if="loading" class="loading" role="status">
        <span></span>正在读取任务…
      </div>
      <template v-else-if="error"
        ><div class="surface-alert"><AlertBox :error="error" /></div>
        <EmptyState
          title="还没有连接到任务服务"
          description="连接后端后，你的任务、执行进度和交付结果会显示在这里。"
          ><a class="button" href="#/connection">查看连接设置</a
          ><button class="text-button" @click="refresh">
            重新加载
          </button></EmptyState
        ></template
      >
      <template v-else-if="data?.items.length"
        ><div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>任务</th>
                <th>状态</th>
                <th>节点进度</th>
                <th>创建时间</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in data.items" :key="run.id">
                <td>
                  <a class="task-title" :href="runHref(run.id)">{{
                    run.title
                  }}</a
                  ><small class="mono">{{ run.id }}</small>
                </td>
                <td><StatusBadge :status="run.status" /></td>
                <td>{{ run.progress.completed }} / {{ run.progress.total }}</td>
                <td>{{ formatDate(run.created_at) }}</td>
                <td>
                  <a :href="runHref(run.id)" class="text-link">查看详情</a>
                </td>
              </tr>
            </tbody>
          </table>
        </div></template
      >
      <EmptyState
        v-else
        :title="
          status || query ? '没有匹配的任务' : '准备好开始第一个任务了吗？'
        "
        :description="
          status || query
            ? '试着调整搜索词或筛选条件。'
            : '描述一个目标，让 Agent 帮你拆解和推进。'
        "
        ><a v-if="!status && !query" class="button primary" href="#/new"
          >新建任务</a
        ></EmptyState
      >
      <div class="list-footer">
        <span>{{
          !error && data ? `共 ${data.total} 条任务` : "任务记录来自后端服务"
        }}</span>
        <div v-if="!error && data" class="button-group">
          <button
            class="button compact"
            :disabled="offset === 0 || loading"
            @click="offset = Math.max(0, offset - 20)"
          >
            上一页</button
          ><button
            class="button compact"
            :disabled="offset + 20 >= data.total || loading"
            @click="offset += 20"
          >
            下一页
          </button>
        </div>
      </div>
    </section>
  </div>
</template>
