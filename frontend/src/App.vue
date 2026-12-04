<script setup>
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from "vue";
import Icon from "./components/Icon.vue";
import AuthGate from "./components/AuthGate.vue";
import HomeView from "./views/HomeView.vue";
import RunsView from "./views/RunsView.vue";
import DetailView from "./views/DetailView.vue";
import ApprovalsView from "./views/ApprovalsView.vue";
import ToolsView from "./views/ToolsView.vue";
import ConnectionView from "./views/ConnectionView.vue";
import { api } from "../api.js";
import { runHref, validateList } from "./format.js";

const path = ref(location.hash.slice(1) || "/new"),
  collapsed = ref(false),
  mobileOpen = ref(false),
  health = ref("checking"),
  recent = ref([]),
  recentError = ref(false);
const section = computed(() =>
  path.value === "/new" || path.value === "/runs/new"
    ? "new"
    : path.value.split("/")[1],
);
const runId = computed(() => {
  try {
    return path.value.startsWith("/runs/") && path.value !== "/runs/new"
      ? decodeURIComponent(path.value.slice(6))
      : null;
  } catch {
    return null;
  }
});
const title = computed(() =>
  runId.value
    ? "任务详情"
    : {
        new: "新的任务",
        runs: "任务空间",
        approvals: "审批中心",
        tools: "工具目录",
        connection: "服务连接",
      }[section.value] || "页面不存在",
);
const nav = [
  { key: "runs", label: "任务空间", icon: "layers" },
  { key: "approvals", label: "审批中心", icon: "shield" },
  { key: "tools", label: "工具目录", icon: "tool" },
];
let ctrl;
async function sync() {
  ctrl?.abort();
  ctrl = new AbortController();
  const signal = ctrl.signal;
  health.value = "checking";
  await Promise.allSettled([
    api
      .health(signal)
      .then((v) => (health.value = v.status === "ok" ? "online" : "offline"))
      .catch((e) => {
        if (e.name !== "AbortError") health.value = "offline";
      }),
    api
      .runs({ limit: 5, offset: 0 }, signal)
      .then(validateList)
      .then((v) => {
        recent.value = v.items;
        recentError.value = false;
      })
      .catch((e) => {
        if (e.name !== "AbortError") {
          recent.value = [];
          recentError.value = true;
        }
      }),
  ]);
}
async function onHash() {
  path.value = location.hash.slice(1) || "/new";
  mobileOpen.value = false;
  await nextTick();
  const main = document.querySelector("#main");
  if (main) main.scrollTop = 0;
}
onMounted(() => {
  window.addEventListener("hashchange", onHash);
});
onBeforeUnmount(() => {
  ctrl?.abort();
  window.removeEventListener("hashchange", onHash);
});
function skip() {
  document.querySelector("#main")?.focus();
}
</script>

<template>
  <AuthGate v-slot="{ user, logout }" @authenticated="sync" @signed-out="ctrl?.abort(); recent = []; recentError = false">
  <a class="skip-link" href="#main" @click.prevent="skip">跳转到主要内容</a>
  <div
    class="app-layout"
    :class="{ 'is-collapsed': collapsed, 'mobile-open': mobileOpen }"
  >
    <button
      v-if="mobileOpen"
      class="sidebar-overlay"
      aria-label="关闭侧栏"
      @click="mobileOpen = false"
    ></button>
    <aside class="sidebar">
      <div class="brand-row">
        <a href="#/new" class="brand" aria-label="Agent Workbench 首页"
          ><span class="brand-mark"><Icon name="layers" :size="23" /></span
          ><span class="brand-text"
            >Workbench<span class="brand-caption">AGENT WORKSPACE</span></span
          ></a
        ><button
          class="icon-button collapse-button"
          :aria-label="collapsed ? '展开侧栏' : '收起侧栏'"
          @click="collapsed = !collapsed"
        >
          <Icon name="panel" :size="17" />
        </button>
      </div>
      <a class="new-task" href="#/new"
        ><Icon name="plus" :size="19" /><span>新建任务</span><kbd>NEW</kbd></a
      >
      <div class="nav-section-label">工作空间</div>
      <nav aria-label="主要导航">
        <a
          v-for="item in nav"
          :key="item.key"
          :href="`#/${item.key}`"
          :class="{ active: section === item.key }"
          :title="item.label"
          :aria-current="section === item.key ? 'page' : undefined"
          ><Icon :name="item.icon" :size="19" /><span>{{ item.label }}</span
          ><span v-if="section === item.key" class="nav-active-marker"></span
        ></a>
      </nav>
      <div class="recent-section">
        <div class="recent-label">
          <span>最近任务</span
          ><button class="icon-button" aria-label="刷新最近任务" @click="sync">
            <Icon name="refresh" :size="14" />
          </button>
        </div>
        <template v-if="recent.length"
          ><a
            v-for="run in recent"
            :key="run.id"
            :href="runHref(run.id)"
            class="recent-item"
            ><Icon name="file" :size="15" /><span>{{ run.title }}</span></a
          ></template
        >
        <div v-else class="recent-empty">
          <Icon name="clock" :size="18" />
          <p>{{ recentError ? "连接服务后查看最近任务" : "还没有任务记录" }}</p>
        </div>
      </div>
      <div class="sidebar-footer">
        <div class="workspace-tag">
          <span class="workspace-avatar">W</span>
          <div>
            <strong>{{ user.username }}</strong><button class="text-button" @click="logout">退出登录</button>
          </div>
        </div>
        <a
          href="#/connection"
          :class="['settings-link', { active: section === 'connection' }]"
          title="服务连接"
          ><Icon name="settings" :size="18" /><span>服务与连接</span
          ><Icon name="chevron" :size="14"
        /></a>
      </div>
    </aside>
    <section class="main-shell">
      <header class="topbar">
        <div class="topbar-left">
          <button
            class="icon-button mobile-toggle"
            aria-label="打开导航"
            @click="mobileOpen = true"
          >
            <Icon name="menu" /></button
          ><span class="topbar-title">{{ title }}</span
          ><span class="topbar-divider"></span
          ><span class="topbar-subtitle">Agent Workbench</span>
        </div>
        <a href="#/connection" class="connection-status" :class="health"
          ><span class="connection-dot"></span
          >{{
            health === "online"
              ? "服务已连接"
              : health === "checking"
                ? "检查连接中"
                : "等待连接"
          }}<Icon name="link" :size="14"
        /></a>
      </header>
      <main id="main" tabindex="-1" :class="{ 'home-main': section === 'new' }">
        <HomeView v-if="section === 'new'" @created="sync" />
        <DetailView v-else-if="runId" :key="runId" :run-id="runId" />
        <RunsView v-else-if="section === 'runs'" />
        <ApprovalsView v-else-if="section === 'approvals'" />
        <ToolsView v-else-if="section === 'tools'" />
        <ConnectionView v-else-if="section === 'connection'" @checked="sync" />
        <div v-else class="page">
          <h1>页面不存在</h1>
          <a class="button" href="#/new">返回首页</a>
        </div>
      </main>
    </section>
  </div>
  </AuthGate>
</template>
