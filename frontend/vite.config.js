import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { cpSync } from "node:fs";

export default defineConfig({
  plugins: [
    vue(),
    {
      name: "publish-api-contract",
      closeBundle() {
        cpSync("contracts", "dist/contracts", { recursive: true });
      },
    },
  ],
  build: { outDir: "dist", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:18081" } },
});
