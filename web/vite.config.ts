import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The session server (Pipecat's runner) listens on 7860; the board reaches it
// through this proxy, so every device talks to one origin. That origin is what
// `tailscale serve` publishes over HTTPS (see the README).
declare const process: { env: Record<string, string | undefined> }; // Node, without @types/node
const server = process.env.TIZZAI_SERVER ?? "http://localhost:7860";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    // Devices on the tailnet reach the board as <machine>.<tailnet>.ts.net.
    allowedHosts: [".ts.net"],
    proxy: { "/api": { target: server, ws: true, xfwd: true } },
  },
});
