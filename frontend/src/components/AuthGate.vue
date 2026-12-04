<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { api } from '../../api.js';
import { draft, pendingCreate } from '../state.js';
import AlertBox from './AlertBox.vue';
const emit = defineEmits(['authenticated', 'signed-out']);
const user = ref(null), checking = ref(true), busy = ref(false), error = ref(null);
const registering = ref(false), username = ref(''), password = ref('');
function clearSession() {
  user.value = null;
  draft.title = ''; draft.goal = '';
  Object.assign(pendingCreate, {key: '', payload: '', uncertain: false});
  emit('signed-out');
}
async function submit() {
  if (busy.value) return;
  busy.value = true; error.value = null;
  try {
    user.value = await (registering.value ? api.register : api.login)({username: username.value, password: password.value});
    password.value = ''; location.hash = '#/new'; emit('authenticated');
  } catch (e) { error.value = e; }
  finally { busy.value = false; }
}
async function logout() {
  try { await api.logout(); clearSession(); location.hash = '#/new'; }
  catch (e) { error.value = e; }
}
onMounted(async () => {
  window.addEventListener('session-expired', clearSession);
  try { user.value = await api.me(); emit('authenticated'); }
  catch (e) { if (e.status !== 401) error.value = e; }
  finally { checking.value = false; }
});
onBeforeUnmount(() => window.removeEventListener('session-expired', clearSession));
</script>
<template>
  <div v-if="checking" class="auth-page"><p role="status">正在打开工作空间…</p></div>
  <template v-else-if="user"><slot :user="user" :logout="logout" /><div v-if="error" class="auth-toast"><AlertBox :error="error" /></div></template>
  <div v-else class="auth-page">
    <section class="surface auth-card">
      <p class="eyebrow">AGENT WORKBENCH</p>
      <h1>{{ registering ? '创建你的工作空间。' : '让目标，开始执行。' }}</h1>
      <p class="auth-description">千问规划 · 工具执行 · 人工审批<br />任务与笔记按账号独立保存。</p>
      <form @submit.prevent="submit">
        <div class="field"><label for="username">用户名</label><input id="username" v-model="username" required pattern="[A-Za-z0-9_]{3,32}" minlength="3" maxlength="32" autocomplete="username" placeholder="3—32 位字母、数字或下划线" :disabled="busy" /></div>
        <div class="field"><label for="password">密码</label><input id="password" v-model="password" type="password" required minlength="10" maxlength="128" :autocomplete="registering ? 'new-password' : 'current-password'" placeholder="至少 10 位" :disabled="busy" /></div>
        <AlertBox :error="error" />
        <button class="button primary" type="submit" :disabled="busy">{{ busy ? '正在处理…' : registering ? '注册并进入' : '登录工作空间' }}</button>
      </form>
      <button class="text-button auth-switch" :disabled="busy" @click="registering = !registering; error = null">{{ registering ? '已有账号？前往登录' : '首次使用？创建账号' }}</button>
    </section>
  </div>
</template>
<style scoped>
.auth-page{min-height:100vh;display:grid;place-items:center;padding:24px;background:radial-gradient(ellipse at 50% 20%,#252439 0,transparent 65%)}
.auth-card{width:min(440px,100%);padding:36px}.auth-card h1{font-size:27px;letter-spacing:-.7px;margin:12px 0}.auth-description{color:var(--muted,#a09dab);line-height:1.9;margin-bottom:28px}.auth-card .field{margin-bottom:18px}.auth-card input{width:100%;padding:12px;border:1px solid #3b3948;border-radius:9px;background:#17161e;color:#eee;font:inherit}.auth-card .primary{width:100%;justify-content:center;margin-top:8px}.auth-switch{margin-top:22px}.auth-toast{position:fixed;bottom:20px;right:20px;z-index:10}
</style>
