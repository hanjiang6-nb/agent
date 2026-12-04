<script setup>
defineProps({
  name: { type: String, default: "spark" },
  size: { type: [Number, String], default: 20 },
});
const paths = {
  spark: "m12 3 2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4Z",
  plus: "M12 5v14M5 12h14",
  menu: "M4 6h16M4 12h16M4 18h16",
  panel: "M4 4h16v16H4zM9 4v16",
  grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  layers: "m12 3 9 5-9 5-9-5ZM3 12l9 5 9-5M3 16l9 5 9-5",
  shield: "m12 3 8 4v5c0 5-8 9-8 9s-8-4-8-9V7ZM8 12l3 3 5-6",
  tool: "M14 5a5 5 0 0 0-6 7l-5 5v4h4l5-5a5 5 0 0 0 7-6l-4 3-4-4Z",
  settings: "M4 7h16M4 17h16M8 4v6M16 14v6",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2",
  file: "M6 3h8l4 4v14H6ZM14 3v5h4M9 12h6M9 16h6",
  search: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM15 15l6 6",
  refresh:
    "M20 7v5h-5M4 17v-5h5M5 7a8 8 0 0 1 14-1l1 6M4 12l1 6a8 8 0 0 0 14-1",
  link: "m9 15 6-6M7 14l-2 2a3 3 0 0 0 4 4l4-4M11 8l4-4a3 3 0 0 1 4 4l-2 2",
  check: "M5 12l4 4L19 6",
  chevron: "m9 5 7 7-7 7",
  down: "m6 9 6 6 6-6",
  back: "m14 6-6 6 6 6",
  close: "m6 6 12 12M6 18 18 6",
  alert: "M12 8v5M12 16v1M10 4 2 19h20L14 4Z",
  folder: "M3 6h7l2 2h9v12H3Z",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  terminal: "m5 7 5 5-5 5M13 17h6",
  git: "M7 4v13M17 4v5c0 3-10 2-10 8M9 4a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM19 4a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM9 19a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  user: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2",
  dots: "M5 12h.01M12 12h.01M19 12h.01",
};
</script>
<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="paths[name] || paths.spark" />
  </svg>
</template>
