import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import {
  configurationVersion,
  handlers,
  improvementRound,
  recipeVersion,
} from "../test-data/fixtures";
import { stubFetch } from "../test-data/fakeFetch";
import { ImprovementView } from "./ImprovementView";

const auth = vi.hoisted(() => ({
  configured: false,
  session: null as { user: { email: string } } | null,
}));

vi.mock("../lib/auth", () => ({ useAuth: () => auth }));

afterEach(() => {
  auth.configured = false;
  auth.session = null;
  cleanup();
  vi.unstubAllGlobals();
});

const proposal = {
  proposal_id: "PRP-1",
  round_id: "RND-1",
  kind: "configuration",
  status: "pending",
  change_summary: "Add a rule about receipts",
  instructions: null,
  recipe: null,
  model: null,
  reasoning_effort: null,
  diff: "+ Ask for receipts",
  proposer_reason: "Receipts were missed",
  handler_id: null,
  handler_reason: null,
  created_at: "2026-03-01T10:00:00Z",
  decided_at: null,
};

const idle = {
  "GET /api/handlers": handlers,
  "GET /api/improvement/rounds": [],
  "GET /api/improvement/rounds/current": null,
  "GET /api/configuration": [configurationVersion()],
  "GET /api/recipes": [recipeVersion()],
};

const waiting = improvementRound({
  status: "waiting_for_change_approval",
  tried_version: null,
});

const waitingRoutes = {
  "GET /api/handlers": handlers,
  "GET /api/improvement/rounds": [waiting],
  "GET /api/improvement/rounds/current": waiting,
  "GET /api/improvement/rounds/RND-1/proposals": [proposal],
  "GET /api/configuration": [configurationVersion()],
  "GET /api/recipes": [recipeVersion()],
};

function confirmWith(label: string) {
  return async () => {
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: label,
      }),
    );
  };
}

it("shows a loading state first", () => {
  stubFetch(idle);
  render(<ImprovementView />);
  expect(screen.getByText("Loading improvement rounds...")).toBeDefined();
});

it("shows an error that says what to do", async () => {
  stubFetch({
    ...idle,
    "GET /api/improvement/rounds": new Error("Backend down"),
  });
  render(<ImprovementView />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Backend down");
  expect(alert.textContent).toContain("Reload the page");
});

it("shows the empty state and starts a round after confirmation", async () => {
  const fetchMock = stubFetch({
    ...idle,
    "POST /api/improvement/rounds": waiting,
  });
  render(<ImprovementView />);

  expect(await screen.findByText(/No improvement rounds yet/)).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: "Start round" }));
  await confirmWith("Start round")();

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/improvement/rounds",
      expect.objectContaining({ method: "POST" }),
    );
  });
  expect((await screen.findByRole("status")).textContent).toBe(
    "Improvement round started.",
  );
});

it("shows the proposal awaiting approval and approves it after confirmation", async () => {
  const fetchMock = stubFetch({
    ...waitingRoutes,
    "POST /api/improvement/proposals/PRP-1/decision": proposal,
  });
  render(<ImprovementView />);

  expect(await screen.findByText("Proposal awaiting approval")).toBeDefined();
  expect(screen.getByText("+ Ask for receipts")).toBeDefined();
  expect(screen.getAllByText("waiting for change approval")).toHaveLength(2);
  const approve: HTMLButtonElement = screen.getByRole("button", {
    name: "Approve proposal",
  });
  expect(approve.disabled).toBe(true);

  fireEvent.change(screen.getByLabelText("Decision note"), {
    target: { value: "Looks right" },
  });
  fireEvent.click(approve);
  await confirmWith("Approve proposal")();

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/improvement/proposals/PRP-1/decision",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("stops an open round only after confirmation", async () => {
  const fetchMock = stubFetch({
    ...waitingRoutes,
    "POST /api/improvement/rounds/RND-1/stop": waiting,
  });
  render(<ImprovementView />);

  fireEvent.click(await screen.findByRole("button", { name: "Stop round" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/stop"))).toBe(
    false,
  );

  fireEvent.click(screen.getByRole("button", { name: "Stop round" }));
  await confirmWith("Stop round")();
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/improvement/rounds/RND-1/stop",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("shows the error when an action fails", async () => {
  stubFetch({
    ...idle,
    "POST /api/improvement/rounds": new Error("A round is already open"),
  });
  render(<ImprovementView />);
  fireEvent.click(await screen.findByRole("button", { name: "Start round" }));
  await confirmWith("Start round")();
  expect(await screen.findByText("A round is already open")).toBeDefined();
});

it("turns the actions off for a handler who cannot sign off over the limit", async () => {
  auth.configured = true;
  auth.session = { user: { email: "sam.reed@undercover.example" } };
  stubFetch(waitingRoutes);
  render(<ImprovementView />);

  const notice = await screen.findByText(/You can follow improvement rounds/);
  expect(notice.textContent).toContain("Sam Reed cannot sign off");
  await screen.findByText("Proposal awaiting approval");
  for (const name of ["Stop round", "Approve proposal", "Reject proposal"]) {
    const button: HTMLButtonElement = screen.getByRole("button", { name });
    expect(button.disabled).toBe(true);
  }
});

it("shows the round's progress steps and the current step", async () => {
  const evaluating = improvementRound({
    status: "evaluating",
    tried_version: null,
    progress: "Evaluation 2 of 3 for version 1",
  });
  stubFetch({
    "GET /api/handlers": handlers,
    "GET /api/improvement/rounds": [evaluating],
    "GET /api/improvement/rounds/current": evaluating,
    "GET /api/improvement/rounds/RND-1/proposals": [],
    "GET /api/configuration": [configurationVersion()],
    "GET /api/recipes": [recipeVersion()],
  });
  render(<ImprovementView />);

  expect(await screen.findByText("Final evaluations")).toBeDefined();
  expect(screen.getByText("Final evaluations").className).toContain("current");
  const steps = screen.getByText("Final evaluations").closest("ol");
  expect(steps).not.toBeNull();
  if (!steps) {
    throw new Error("Progress steps list not found");
  }
  expect(within(steps).getByText("Verdict").className).toContain("pending");
  expect(screen.getByText("Evaluation 2 of 3 for version 1")).toBeDefined();
});

it("shows the before and after model settings on a configuration proposal", async () => {
  stubFetch({
    ...waitingRoutes,
    "GET /api/improvement/rounds/RND-1/proposals": [
      { ...proposal, model: "openai/gpt-4o", reasoning_effort: "high" },
    ],
  });
  render(<ImprovementView />);

  await screen.findByText("Proposal awaiting approval");
  expect(screen.getByText("openai/gpt-4o-mini")).toBeDefined();
  expect(screen.getByText("openai/gpt-4o")).toBeDefined();
  expect(screen.getByText("medium")).toBeDefined();
  expect(screen.getByText("high")).toBeDefined();
});

it("shows the version and recipe diff for a tried round in the history", async () => {
  const tried = improvementRound({
    round_id: "RND-2",
    status: "finished",
    tried_version: 2,
    recipe_version: 1,
    verdict: "kept",
  });
  stubFetch({
    "GET /api/handlers": handlers,
    "GET /api/improvement/rounds": [tried],
    "GET /api/improvement/rounds/current": null,
    "GET /api/configuration": [
      configurationVersion({ version: 2, diff: "+ Ask for receipts" }),
    ],
    "GET /api/recipes": [recipeVersion({ version: 1, diff: null })],
  });
  render(<ImprovementView />);

  const summary = await screen.findByText("RND-2");
  expect(summary.closest("details")).not.toBeNull();
  fireEvent.click(summary);
  expect(screen.getByText("+ Ask for receipts")).toBeDefined();
});

it("explains a failed round in the history", async () => {
  const failed = improvementRound({
    round_id: "RND-3",
    status: "error",
    error_reason: "The inference provider timed out.",
    progress: "Evaluating the new version",
  });
  stubFetch({
    "GET /api/handlers": handlers,
    "GET /api/improvement/rounds": [failed],
    "GET /api/improvement/rounds/current": null,
    "GET /api/configuration": [],
    "GET /api/recipes": [],
  });
  render(<ImprovementView />);

  fireEvent.click(await screen.findByText("RND-3"));
  expect(screen.getByText("The inference provider timed out.")).toBeDefined();
  expect(screen.getByText("Evaluating the new version")).toBeDefined();
});

it("shows why an improvement round stopped in its history", async () => {
  const stopped = improvementRound({
    round_id: "RND-4",
    status: "stopped",
    error_reason: "The agent stopped sending heartbeats.",
  });
  stubFetch({
    "GET /api/handlers": handlers,
    "GET /api/improvement/rounds": [stopped],
    "GET /api/improvement/rounds/current": null,
    "GET /api/configuration": [],
    "GET /api/recipes": [],
  });
  render(<ImprovementView />);

  fireEvent.click(await screen.findByText("RND-4"));
  expect(
    screen.getByText("The agent stopped sending heartbeats."),
  ).toBeDefined();
});
