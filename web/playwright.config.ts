import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

// The board tests run against their own servers, apart from a dev session on 5173/7860:
// the session server with a scripted fake tutor (no network, no quota) and the board on Vite.
// TIZZAI_FAKE_SERVER_PORT and TIZZAI_WEB_PORT let several checkouts run them side by side.
const SERVER = Number(process.env.TIZZAI_FAKE_SERVER_PORT ?? 7869);
const BOARD = Number(process.env.TIZZAI_WEB_PORT ?? 5199);
const STATE_DIR = process.env.TIZZAI_STATE_DIR ?? `/tmp/tizzai-web-tests-${SERVER}-${BOARD}`;

export default defineConfig({
  testDir: "tests",
  // One session server, one session: tests take turns.
  workers: 1,
  webServer: [
    {
      command: `uv run python -m tizzai.fake_server --port ${SERVER}`,
      cwd: "..",
      env: {
        TIZZAI_FAKE_SESSION: "web/tests/fake/session.yaml",
        TIZZAI_PAIRING_OPEN: "1",
        TIZZAI_STATE_DIR: STATE_DIR,
        LOGURU_LEVEL: "WARNING",
      },
      url: `http://localhost:${SERVER}/api/live/health`,
      reuseExistingServer: false,
    },
    {
      command: `npx vite --port ${BOARD} --strictPort`,
      // The voice stays on WebRTC unless a test asks for another transport (?voice=):
      // under CPU load, "auto" could move a slow WebRTC connection to the WebSocket.
      env: { TIZZAI_SERVER: `http://localhost:${SERVER}`, VITE_TIZZAI_VOICE: "webrtc" },
      url: `http://localhost:${BOARD}`,
      reuseExistingServer: false,
    },
  ],
  use: {
    baseURL: `http://localhost:${BOARD}`,
    browserName: "chromium",
    // The voice device's microphone: Chromium's fake device, allowed without a prompt.
    // Loopback ICE candidates let WebRTC connect on a machine with no LAN route.
    launchOptions: {
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--allow-loopback-in-peer-connection",
      ],
    },
    permissions: ["microphone"],
  },
  projects: [{ name: "laptop", use: { viewport: { width: 1440, height: 900 } } }],
});
