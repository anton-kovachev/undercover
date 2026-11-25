import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { handlers, improvementRound } from "../test-data/fixtures";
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
