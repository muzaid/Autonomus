import { defineConfig, devices } from "@playwright/test";

// End-to-end tests against real servers: a throwaway API (fresh SQLite, real migrations) on :8100,
// a production web build on :3100, and test doubles for the model and mail server (e2e/stubs.py).
// They use their own ports and build folder, so a running dev setup is not touched.
// E2E_PYTHON: the API's Python (CI: "python"; locally e.g. ../api/.venv/Scripts/python.exe).
const python = process.env.E2E_PYTHON ?? "python";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: { baseURL: "http://127.0.0.1:3100", trace: "retain-on-failure", ...devices["Desktop Chrome"] },
  webServer: [
    { command: `"${python}" e2e/stubs.py`, url: "http://127.0.0.1:8799/", reuseExistingServer: false, timeout: 30_000 },
    { command: `"${python}" e2e/start_api.py`, url: "http://127.0.0.1:8100/health/live", reuseExistingServer: false,
      timeout: 120_000 },
    {
      command: "npx next build && npx next start -p 3100 -H 127.0.0.1",
      url: "http://127.0.0.1:3100/login",
      reuseExistingServer: false,
      timeout: 400_000,
      env: { NEXT_DIST_DIR: ".next-e2e", NEXUS_API_URL: "http://127.0.0.1:8100" },
    },
  ],
});
