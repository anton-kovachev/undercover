import { defineConfig } from "@playwright/test";
import { OFFLINE_ENV } from "./e2e/offline-env";

const BACKEND_PORT = 8102;

export default defineConfig({
  testDir: "e2e-static",
  outputDir: "e2e-static/test-results",
  reporter: "list",
  workers: 1,
  use: {
    baseURL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
  },
  webServer: {
    command: `uv run -m uvicorn backend.demo_app:app --port ${String(BACKEND_PORT)}`,
    url: `http://127.0.0.1:${String(BACKEND_PORT)}/api/health`,
    reuseExistingServer: false,
    env: {
      ...OFFLINE_ENV,
      DATABASE_PATH: ":memory:",
      UNDERCOVER_API_KEY: "test-agent-key",
    },
  },
});
