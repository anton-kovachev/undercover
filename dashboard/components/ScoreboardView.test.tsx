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
import { ScoreboardView } from "./ScoreboardView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("starts an evaluation on the chosen set and size after confirmation", async () => {
  const fetchMock = stubFetch({
    "GET /api/evaluations": [],
    "POST /api/evaluations/run": { status: "started", evaluation_id: "EVL-1" },
  });
  render(<ScoreboardView />);

  expect(await screen.findByText("No evaluations yet.")).toBeDefined();
  fireEvent.change(screen.getByLabelText("Set"), {
    target: { value: "held_out" },
  });
  fireEvent.change(screen.getByLabelText("Size"), {
    target: { value: "whole" },
  });
  fireEvent.change(screen.getByLabelText("Concurrency"), {
    target: { value: "4" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Create evaluation" }));

  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("every claim of the held-out set");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Create evaluation" }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/evaluations/run",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          set_label: "held_out",
          tiny: false,
          concurrency: 4,
        }),
      }),
    );
  });
});

it("defaults to the tiny evaluation set and can be cancelled", async () => {
  const fetchMock = stubFetch({ "GET /api/evaluations": [] });
  render(<ScoreboardView />);

  fireEvent.click(
    await screen.findByRole("button", { name: "Create evaluation" }),
  );
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("5 claims of the evaluation set");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(
    false,
  );
});

const runningEvaluation = {
  evaluation_id: "EVL-1",
  set_label: "evaluation",
  concurrency: 5,
  model: "stub",
  reasoning_effort: "default",
  status: "running",
  created_at: "2024-01-01T00:00:00Z",
  started_at: "2024-01-01T00:00:00Z",
  completed_at: null,
  summary: null,
  metrics: {
    decision_accuracy: null,
    accuracy: null,
    mistake_cost: null,
    straight_through_rate: null,
    model_cost_per_claim: null,
    time_per_claim: null,
    whole_run_time: null,
    average_grade: null,
    grade_coverage: 0,
    judge_cost: 0,
  },
  claims: [],
  configuration_version: 1,
};

it("shows the reason an evaluation stopped", async () => {
  stubFetch({
    "GET /api/evaluations": [
      {
        ...runningEvaluation,
        status: "stopped",
        summary: "The agent stopped sending heartbeats.",
      },
    ],
  });
  render(<ScoreboardView />);

  expect(
    await screen.findByText("The agent stopped sending heartbeats."),
  ).toBeDefined();
});

it("stops a running evaluation after confirmation", async () => {
  const fetchMock = stubFetch({
    "GET /api/evaluations": [runningEvaluation],
    "POST /api/evaluations/EVL-1/stop": {
      ...runningEvaluation,
      status: "stopped",
    },
  });
  render(<ScoreboardView />);

  fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Stop evaluation" }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/evaluations/EVL-1/stop",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ reason: "Stopped by a handler" }),
      }),
    );
  });
  expect(await screen.findByText("Evaluation EVL-1 stopped.")).toBeDefined();
});
