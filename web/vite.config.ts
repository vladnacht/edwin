import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Served by the Python server from web/dist; `base: "./"` keeps the asset URLs relative.
export default defineConfig({
  plugins: [react()],
  base: "./",
  build: { outDir: "dist", emptyOutDir: true },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8787",
      "/ws": { target: "ws://127.0.0.1:8787", ws: true },
    },
  },
});
