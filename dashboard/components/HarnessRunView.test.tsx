import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { stubFetch } from "../test-data/fakeFetch";
import { HarnessRunView } from "./HarnessRunView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function confirm(label: string) {
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: label,
    }),
  );
}

const run = {
  run_id: "RUN-1",
  status: "running" as const,
  claim_cap: 3,
  summary: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  todos: [
    {
      claim_id: "CLM-1001",
      status: "in_progress" as const,
      outcome: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
};

it("pauses and cancels a running queue run", async () => {
  const fetchMock = stubFetch({
    "GET /api/runs/current": run,
    "POST /api/runs/RUN-1/pause": { ...run, status: "paused" },
    "POST /api/runs/RUN-1/cancel": { ...run, status: "cancelled" },
  });
  render(<HarnessRunView />);

  fireEvent.click(await screen.findByRole("button", { name: "Pause run" }));
  await confirm("Pause run");

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/runs/RUN-1/pause",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("cancels a run only after confirmation", async () => {
  const fetchMock = stubFetch({
    "GET /api/runs/current": run,
    "POST /api/runs/RUN-1/cancel": { ...run, status: "cancelled" },
  });
  render(<HarnessRunView />);

  fireEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Cancel",
    }),
  );
  expect(fetchMock).not.toHaveBeenCalledWith(
    "/api/runs/RUN-1/cancel",
    expect.anything(),
  );

  fireEvent.click(screen.getByRole("button", { name: "Cancel run" }));
  await confirm("Cancel run");
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/runs/RUN-1/cancel",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("resumes a paused queue run with its claim cap", async () => {
  const pausedRun = { ...run, status: "paused" as const };
  const fetchMock = stubFetch({
    "GET /api/runs/current": pausedRun,
    "POST /api/runs/RUN-1/resume": { ...run, status: "running" },
  });
  render(<HarnessRunView />);

  fireEvent.click(await screen.findByRole("button", { name: "Resume run" }));
  await confirm("Resume run");

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/runs/RUN-1/resume",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ concurrency: 3 }),
      }),
    );
  });
});

it("clears the panel once the newest run has finished", async () => {
  stubFetch({ "GET /api/runs/current": { ...run, status: "completed" } });
  const { container } = render(<HarnessRunView />);

  await waitFor(() => {
    expect(screen.queryByText("Loading current run")).toBeNull();
  });
  expect(screen.queryByText("Current agent run")).toBeNull();
  expect(container.innerHTML).toBe("");
});

it("clears the panel once the newest run was cancelled", async () => {
  stubFetch({ "GET /api/runs/current": { ...run, status: "cancelled" } });
  const { container } = render(<HarnessRunView />);

  await waitFor(() => {
    expect(screen.queryByText("Loading current run")).toBeNull();
  });
  expect(screen.queryByText("Current agent run")).toBeNull();
  expect(container.innerHTML).toBe("");
});

it("shows why a dispatch was stopped", async () => {
  stubFetch({
    "GET /api/runs/current": {
      ...run,
      status: "stopped",
      summary: "The agent stopped sending heartbeats.",
    },
  });
  render(<HarnessRunView />);

  expect(
    await screen.findByText("The agent stopped sending heartbeats."),
  ).toBeDefined();
  expect(screen.queryByRole("button", { name: "Pause run" })).toBeNull();
});

it("explains in plain language that an open breaker paused new work", async () => {
  stubFetch({
    "GET /api/runs/current": { ...run, status: "paused" },
    "GET /api/breakers": [
      {
        category: "model",
        state: "open",
        consecutive_failures: 3,
        opened_at: "2026-01-01T00:00:00Z",
        reason: "TimeoutError: no reply",
        retry_after: "2026-01-01T00:01:00Z",
      },
      {
        category: "backend",
        state: "closed",
        consecutive_failures: 0,
        opened_at: null,
        reason: null,
        retry_after: null,
      },
    ],
  });
  render(<HarnessRunView />);

  const notice = await screen.findByText(/New work is paused/);
  expect(notice.textContent).toContain("the AI model provider");
  expect(notice.textContent).toContain("TimeoutError: no reply");
  expect(screen.queryByText(/UnderCover backend/)).toBeNull();
});

it("shows the run's recorded activity for coordinator and claim worker events", async () => {
  stubFetch({
    "GET /api/runs/current": run,
    "GET /api/runs/RUN-1/activity": [
      {
        activity_id: 1,
        run_id: "RUN-1",
        claim_id: null,
        source: "coordinator",
        kind: "run_started",
        message: "Queue run started",
        created_at: "2026-01-01T00:00:00Z",
      },
      {
        activity_id: 2,
        run_id: "RUN-1",
        claim_id: "CLM-1001",
        source: "claim_worker",
        kind: "tool_call",
        message: "Read the claim.",
        created_at: "2026-01-01T00:00:01Z",
      },
    ],
  });
  render(<HarnessRunView />);

  fireEvent.click(await screen.findByText("Run activity"));
  expect(await screen.findByText("Queue run started")).toBeDefined();
  expect(await screen.findByText("Read the claim.")).toBeDefined();
  expect(screen.getAllByRole("link", { name: "CLM-1001" })).toHaveLength(2);
});
