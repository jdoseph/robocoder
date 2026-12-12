import { defineConfig } from "@playwright/test";

const port = 4173;
export default defineConfig({
  testDir: "tests",
  webServer: {
    command: "node server.mjs",
    url: `http://localhost:${port}/web/index.html`,
    env: { PORT: String(port) },
    reuseExistingServer: false,
  },
  use: { baseURL: `http://localhost:${port}` },
});
