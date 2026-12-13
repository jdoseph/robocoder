import { defineConfig } from "@playwright/test";

const port = Number(process.env.PW_PORT || 4173);
export default defineConfig({
  testDir: "tests",
  webServer: {
    command: "node server.mjs",
    url: `http://localhost:${port}/web/index.html`,
    env: { PORT: String(port) },
    reuseExistingServer: false,
  },
  use: { baseURL: `http://localhost:${port}`, channel: "chrome", viewport: { width: 1280, height: 800 } },
});
