import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const localServer = {
  host: "127.0.0.1",
  port: 5173,
  strictPort: true,
  allowedHosts: process.env.CRATE_TUNNEL_HOST ? [process.env.CRATE_TUNNEL_HOST] : [],
  proxy: { "/api": "http://127.0.0.1:8000" },
};

export default defineConfig({
  plugins: [react()],
  server: localServer,
  preview: localServer,
  test: { environment: "jsdom" },
});
