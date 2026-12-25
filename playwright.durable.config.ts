import { defineConfig } from "@playwright/test";
import { OFFLINE_ENV } from "./e2e/offline-env";

const STAND_IN_PORT = 8003;
const BACKEND_PORT = 8101;
const DASHBOARD_PORT = 3101;

// Durable sign-off dispatch needs a real handoff between three processes:
// the stand-in agent service, a backend configured in durable mode, and the
// dashboard. It has its own ports, so it never touches the plain e2e run.
export default defineConfig({
  testDir: "e2e-durable",
  outputDir: "e2e-durable/test-results",
  reporter: "list",
  workers: 1,
  use: {
    baseURL: `http://localhost:${String(DASHBOARD_PORT)}`,
    extraHTTPHeaders: { "X-API-Key": "test-agent-key" },
  },
  webServer: [
    {
      command: `uv run -m uvicorn agent.standin:app --port ${String(STAND_IN_PORT)}`,
      url: `http://127.0.0.1:${String(STAND_IN_PORT)}/health`,
      reuseExistingServer: false,
      env: {
        ...OFFLINE_ENV,
        BACKEND_URL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
        UNDERCOVER_API_KEY: "test-agent-key",
      },
    },
    {
      command: `uv run -m uvicorn backend.demo_durable_app:app --port ${String(BACKEND_PORT)}`,
      url: `http://127.0.0.1:${String(BACKEND_PORT)}/api/health`,
      reuseExistingServer: false,
      env: {
        ...OFFLINE_ENV,
        DATABASE_PATH: ":memory:",
        BACKEND_URL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
        UNDERCOVER_AGENT: `http://127.0.0.1:${String(STAND_IN_PORT)}`,
        UNDERCOVER_API_KEY: "test-agent-key",
      },
    },
    {
      command: `npx next dev dashboard --port ${String(DASHBOARD_PORT)}`,
      url: `http://localhost:${String(DASHBOARD_PORT)}`,
      reuseExistingServer: false,
      env: {
        ...OFFLINE_ENV,
        BACKEND_URL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
        NEXT_DIST_DIR: ".next-e2e-durable",
      },
    },
  ],
});
