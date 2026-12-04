<script setup>
import Icon from "./Icon.vue";
defineProps({ error: Object });
</script>
<template>
  <div v-if="error" class="alert-box" role="alert">
    <Icon name="alert" />
    <div>
      <strong>{{ error.message }}</strong>
      <p v-if="error.uncertain">
        操作可能已经生效，请先核对任务状态。原内容重试会复用幂等键。
      </p>
      <small v-if="error.requestId">请求编号：{{ error.requestId }}</small>
    </div>
  </div>
</template>
