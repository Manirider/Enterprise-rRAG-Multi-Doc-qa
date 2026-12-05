import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Vite config for the enterprise multi-document QA frontend.
// The dev server proxies /api and /ws to the backend so relative URLs work
// when VITE_API_BASE_URL is left at its default.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
      "/ws": {
        target: "ws://localhost:8000",
        ws: true,
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
    chunkSizeWarningLimit: 900,
  },
});
