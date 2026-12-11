<script setup>
import { computed } from "vue";
import Icon from "./Icon.vue";

const props = defineProps({ receipt: { type: Object, required: true } });
const phase = computed(() => ({
  queued: "等待发送", delivered: "飞书已送达", needs_confirmation: "待核验送达结果",
})[props.receipt.status] || "未发送");
</script>

<template>
  <details class="reminder-receipt" data-testid="task-reminder-receipt">
    <summary><Icon name="clock" :size="14"/> 催办回执 · {{ phase }}</summary>
    <p v-if="receipt.task_title"><strong>{{ receipt.task_title }}</strong></p>
    <p>{{ receipt.message }}</p>
  </details>
</template>

<style scoped>
.reminder-receipt { margin-top: 12px; font-size: 13px; color: var(--dot-muted); }
.reminder-receipt summary { cursor: pointer; color: var(--dot-accent); }
.reminder-receipt p { margin: 5px 0; }
</style>
