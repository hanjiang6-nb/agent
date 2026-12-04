<script setup>
import { api } from "../../api.js";
import { useResource } from "../composables/useResource.js";
import { validateList } from "../format.js";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
import EmptyState from "../components/EmptyState.vue";
const { data, error, loading, refresh } = useResource(async (signal) =>
  validateList(await api.tools(signal)),
);
</script>
<template>
  <div class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">CAPABILITIES</p>
        <h1>让目标拥有执行力。</h1>
        <p>Agent 可以使用的工具，以及每次调用必须遵守的边界。</p>
      </div>
      <button class="button" @click="refresh">
        <Icon name="refresh" :size="17" />刷新目录
      </button>
    </div>
    <div v-if="loading" class="loading" role="status">
      <span></span>正在读取工具…
    </div>
    <template v-else-if="error"
      ><AlertBox :error="error" />
      <section class="surface">
        <EmptyState
          title="工具目录暂不可用"
          description="连接后端并注册工具后，这里会显示实际可用的能力。"
          icon="tool"
          ><button class="button" @click="refresh">重新加载</button></EmptyState
        >
      </section></template
    >
    <div v-else-if="data?.items.length" class="tool-grid">
      <article
        v-for="tool in data.items"
        :key="tool.name"
        class="surface tool-card"
      >
        <div class="tool-top">
          <span class="tool-symbol"><Icon name="tool" :size="22" /></span
          ><span class="tag" :class="{ accent: tool.effect === 'write' }">{{
            tool.effect === "write" ? "写入 · 需确认" : "只读工具"
          }}</span>
        </div>
        <h2>{{ tool.name }}</h2>
        <p>{{ tool.description }}</p>
        <dl>
          <div>
            <dt>所需权限</dt>
            <dd>{{ tool.required_permissions.join("、") || "无额外权限" }}</dd>
          </div>
          <div>
            <dt>超时上限</dt>
            <dd>{{ tool.timeout_seconds }} 秒</dd>
          </div>
        </dl>
        <details>
          <summary>查看输入与输出定义</summary>
          <pre>{{
            JSON.stringify(
              { input: tool.input_schema, output: tool.output_schema },
              null,
              2,
            )
          }}</pre>
        </details>
      </article>
    </div>
    <section v-else class="surface">
      <EmptyState
        title="还没有可用工具"
        description="注册工具并授予调用权限后，工具会出现在这里。"
        icon="tool"
      />
    </section>
  </div>
</template>
