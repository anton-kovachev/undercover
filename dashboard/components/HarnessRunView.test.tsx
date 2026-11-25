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
