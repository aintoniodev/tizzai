import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The session server (Pipecat's runner) listens on 7860; the board reaches it
// through this proxy, so the browser talks to one origin.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/api": "http://localhost:7860" },
  },
});
