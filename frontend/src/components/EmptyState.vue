<script setup>
import Icon from "./Icon.vue";
defineProps({
  title: String,
  description: String,
  icon: { type: String, default: "layers" },
});
</script>
<template>
  <div class="empty-state">
    <div class="empty-symbol"><Icon :name="icon" :size="28" /></div>
    <h3>{{ title }}</h3>
    <p>{{ description }}</p>
    <slot />
  </div>
</template>
