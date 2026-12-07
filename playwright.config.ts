import { defineConfig } from "@playwright/test";

const BACKEND_PORT = 8100;
const DASHBOARD_PORT = 3100;

// The e2e run has its own ports, an in-memory database and the scripted demo
// agent, so it never touches your dev servers, your data or a model.
export default defineConfig({
  testDir: "e2e",
  outputDir: "e2e/test-results",
  reporter: "list",
  workers: 1,
  use: {
    baseURL: `http://localhost:${String(DASHBOARD_PORT)}`,
    extraHTTPHeaders: { "X-API-Key": "test-agent-key" },
  },
  webServer: [
    {
      command: `uv run -m uvicorn backend.demo_app:app --port ${String(BACKEND_PORT)}`,
      url: `http://127.0.0.1:${String(BACKEND_PORT)}/api/health`,
      reuseExistingServer: false,
      env: {
        DATABASE_PATH: ":memory:",
        DATABASE_URL: "",
        BACKEND_URL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
        UNDERCOVER_AGENT: "",
        DURABLE_CHECKPOINTER: "memory",
        UNDERCOVER_API_KEY: "test-agent-key",
        LANGFUSE_PUBLIC_KEY: "",
        LANGFUSE_SECRET_KEY: "",
      },
    },
    {
      command: `npx next dev dashboard --port ${String(DASHBOARD_PORT)}`,
      url: `http://localhost:${String(DASHBOARD_PORT)}`,
      reuseExistingServer: false,
      env: {
        BACKEND_URL: `http://127.0.0.1:${String(BACKEND_PORT)}`,
        NEXT_DIST_DIR: ".next-e2e",
      },
    },
  ],
});
