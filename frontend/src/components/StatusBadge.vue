<script setup>
import { labels } from "../format.js";
defineProps({ status: String });
</script>
<template>
  <span class="status-badge" :data-status="status">{{
    labels[status] || status
  }}</span>
</template>
