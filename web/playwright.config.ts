import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

// TIZZAI_WEB_PORT lets several checkouts run their board tests side by side.
const port = Number(process.env.TIZZAI_WEB_PORT ?? 5173);

export default defineConfig({
  testDir: "tests",
  webServer: { command: `npx vite --port ${port}`, url: `http://localhost:${port}`, reuseExistingServer: true },
  use: { baseURL: `http://localhost:${port}` },
  projects: [
    { name: "laptop", use: { browserName: "chromium", viewport: { width: 1440, height: 900 } } },
  ],
});
