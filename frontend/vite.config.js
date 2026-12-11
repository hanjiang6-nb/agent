import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { cpSync } from "node:fs";

// Nginx serves the Feishu assistant at /. Keep Vite's local entry in sync while
// preserving the standalone runtime console at /index.html.
function useAssistantIndex(server) {
  server.middlewares.use((request, _response, next) => {
    const url = new URL(request.url, "http://localhost");
    if (url.pathname === "/") request.url = "/employee.html" + url.search;
    next();
  });
}

export default defineConfig({
  plugins: [
    vue(),
    { name: "assistant-index", configureServer: useAssistantIndex, configurePreviewServer: useAssistantIndex },
    {
      name: "publish-api-contract",
      closeBundle() {
        cpSync("contracts", "dist/contracts", { recursive: true });
      },
    },
  ],
  build: { outDir: "dist", emptyOutDir: true, rollupOptions: { input: { main: "index.html", employee: "employee.html" } } },
  server: { proxy: { "/api": "http://127.0.0.1:18081" } },
});
