<script setup>
import { api } from "../../api.js";
import { useResource } from "../composables/useResource.js";
import Icon from "../components/Icon.vue";
import AlertBox from "../components/AlertBox.vue";
const emit = defineEmits(["checked"]);
const { data, error, loading, refresh } = useResource((signal) =>
  api.health(signal),
);
async function check() {
  await refresh();
  emit("checked");
}
const endpoints = [
  ["GET", "/health", "服务状态"],
  ["POST", "/auth/register", "注册账号"],
  ["POST", "/auth/login", "登录"],
  ["GET", "/auth/me", "当前身份"],
  ["POST", "/auth/logout", "退出登录"],
  ["GET", "/runs", "任务列表"],
  ["POST", "/runs", "创建任务"],
  ["GET", "/runs/{id}", "执行详情"],
  ["GET", "/runs/{id}/events", "执行事件"],
  ["GET", "/runs/{id}/result", "任务交付"],
  ["POST", "/runs/{id}/messages", "补充信息"],
  ["GET", "/approvals", "审批列表"],
  ["POST", "/approvals/{id}/decision", "审批决定"],
  ["GET", "/tools", "工具目录"],
];
</script>
<template>
  <div class="page">
    <div class="page-heading">
      <div>
        <p class="eyebrow">CONNECTIONS</p>
        <h1>连接你的执行引擎。</h1>
        <p>界面负责呈现，后端负责身份、规划与执行。</p>
      </div>
      <button class="button" :disabled="loading" @click="check">
        <Icon name="refresh" :size="17" />{{ loading ? "检查中" : "检查连接" }}
      </button>
    </div>
    <div class="connection-grid">
      <section class="surface connection-card">
        <div class="section-title">
          <span class="tool-symbol"><Icon name="terminal" :size="21" /></span>
          <div>
            <h2>Agent Runtime</h2>
            <p>同源 API · 版本 v1</p>
          </div>
          <span
            class="tag"
            :class="{ accent: data?.status === 'ok' && !error }"
            >{{
              error
                ? "未连接"
                : loading
                  ? "检查中"
                  : data?.status === "ok"
                    ? "已连接"
                    : "未就绪"
            }}</span
          >
        </div>
        <AlertBox :error="error" />
        <p v-if="data && !error" class="connection-success">
          服务版本：{{ data.version }} ·
          {{ data.status === "ok" ? "后端已就绪" : "后端尚未就绪" }}
          · {{ data.worker_online ? '执行器在线' : '执行器离线，任务将等待处理' }}
        </p>
        <div class="connection-address">
          <span>请求前缀</span><code>/api/v1</code>
        </div>
        <p class="muted small-copy">
          通过 Docker 代理访问后端。模型凭证由服务端管理，不保存在浏览器中。
        </p>
        <div class="connection-links">
          <a
            class="button"
            href="/contracts/openapi.json"
            target="_blank"
            rel="noopener"
            >OpenAPI 契约</a
          ><a
            class="text-link"
            href="/contracts/BACKEND.md"
            target="_blank"
            rel="noopener"
            >后端对接说明</a
          >
        </div>
      </section>
      <aside class="surface connection-guide">
        <h2>从这里开始联调</h2>
        <ol>
          <li>
            <strong>连接与身份</strong
            ><span>健康检查、会话认证与权限校验。</span>
          </li>
          <li>
            <strong>任务与执行</strong><span>创建、查询、节点状态与事件。</span>
          </li>
          <li>
            <strong>审批与交付</strong
            ><span>操作确认、执行结果与证据来源。</span>
          </li>
        </ol>
      </aside>
    </div>
    <section class="surface endpoint-panel">
      <div class="section-heading">
        <h2>接口目录</h2>
        <span class="tag">{{ endpoints.length }} 个接口</span>
      </div>
      <div
        v-for="[method, path, label] in endpoints"
        :key="method + path"
        class="endpoint-row"
      >
        <code class="method" :class="{ post: method === 'POST' }">{{
          method
        }}</code
        ><code>{{ path }}</code
        ><span>{{ label }}</span>
      </div>
    </section>
  </div>
</template>
