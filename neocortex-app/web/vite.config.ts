import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The build goes straight into the FastAPI static folder, so deploying needs no Node.
// During development, `npm run dev` proxies the API and the shared sign-in script to a running NeoCortex on :8000.
export default defineConfig({
  plugins: [react()],
  base: "/static/ask/",
  build: {
    outDir: "../app/static/ask",
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/static/common.js": "http://127.0.0.1:8000",
    },
  },
});
