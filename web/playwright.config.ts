import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests",
  webServer: { command: "npx vite --port 5173", url: "http://localhost:5173", reuseExistingServer: true },
  use: { baseURL: "http://localhost:5173" },
  projects: [
    { name: "laptop", use: { browserName: "chromium", viewport: { width: 1440, height: 900 } } },
  ],
});
