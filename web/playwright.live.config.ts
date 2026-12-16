import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests",
  testMatch: "live.e2e.ts",
  webServer: { command: "npx vite --port 5173", url: "http://localhost:5173", reuseExistingServer: true },
  use: {
    baseURL: "http://localhost:5173",
    browserName: "chromium",
    viewport: { width: 1440, height: 900 },
    permissions: ["microphone"],
    launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] },
  },
});
