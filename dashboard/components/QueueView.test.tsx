import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { customerIdentities, queue, waitingClaim } from "../test-data/fixtures";
import { stubFetch as stubRoutes, type Routes } from "../test-data/fakeFetch";
import { QueueView } from "./QueueView";

function stubFetch(routes: Routes) {
  return stubRoutes({
    "GET /api/claims/customer-identities": customerIdentities,
    ...routes,
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows counts per status and filters the table", async () => {
  stubFetch({ "GET /api/claims": queue });
  render(<QueueView />);
  expect(await screen.findByText("All (4)")).toBeDefined();
  expect(screen.getByText("Waiting (1)")).toBeDefined();
  expect(screen.getByText("In progress (0)")).toBeDefined();
  expect(screen.getByText("Error (1)")).toBeDefined();
  fireEvent.click(screen.getByText("Error (1)"));
  expect(screen.getByTitle("The inference provider timed out.")).toBeDefined();
  fireEvent.click(screen.getByText("Decided (1)"));
  expect(screen.queryByText("CLM-1001")).toBeNull();
  expect(screen.getByText("CLM-1004")).toBeDefined();
  fireEvent.click(screen.getByText("In progress (0)"));
  expect(screen.getByText("No claims with this status.")).toBeDefined();
});

it("matches customer identities to claim rows when filtering", async () => {
  stubFetch({
    "GET /api/claims": queue,
    "GET /api/claims/customer-identities": [...customerIdentities].reverse(),
  });
  render(<QueueView />);
  const first = (await screen.findByText("CLM-1001")).closest("tr");
  if (!first) throw new Error("Missing claim row");
  expect(within(first).getByText("Maya Patel")).toBeDefined();
  expect(within(first).getByText("CUS-3001")).toBeDefined();
  const second = screen.getByText("CLM-1003").closest("tr");
  if (!second) throw new Error("Missing claim row");
  expect(within(second).getByText("Alex Chen")).toBeDefined();
  expect(within(second).getByText("CUS-3003")).toBeDefined();
  fireEvent.click(screen.getByText("Decided (1)"));
  const decided = screen.getByText("CLM-1004").closest("tr");
  if (!decided) throw new Error("Missing claim row");
  expect(within(decided).getByText("Name unavailable")).toBeDefined();
  expect(within(decided).getByText("CUS-3004")).toBeDefined();
});

it("keeps claims visible if customer identities fail to load", async () => {
  stubFetch({
    "GET /api/claims": queue,
    "GET /api/claims/customer-identities": new Error("Identity service failed"),
  });
  render(<QueueView />);
  expect(await screen.findByText("CLM-1001")).toBeDefined();
  expect(
    await screen.findByText(
      /Could not load customer details: Identity service failed/,
    ),
  ).toBeDefined();
});

it("groups decisions by policy wording category with hover percentages", async () => {
  const claims = [
    ...queue,
    {
      ...waitingClaim,
      claim_id: "CLM-1026",
      claim_type: "trip_delay",
      decision: "refer" as const,
      status: "decided" as const,
    },
    {
      ...waitingClaim,
      claim_id: "CLM-1027",
      claim_type: "trip_delay",
      decision: "refer" as const,
      status: "decided" as const,
    },
    {
      ...waitingClaim,
      claim_id: "CLM-1028",
      claim_type: "passport",
      decision: "refer" as const,
      status: "decided" as const,
    },
  ];
  stubFetch({ "GET /api/claims": claims });
  render(<QueueView />);

  expect(
    await screen.findByRole("heading", {
      name: "Decisions by policy wording category",
    }),
  ).toBeDefined();
  expect(
    screen.getByRole("img", {
      name: "Approved claims by policy wording category",
    }),
  ).toBeDefined();
  expect(screen.getByText("Trip Delay: 1")).toBeDefined();
  expect(
    screen.getByText("Trip Delay: 1 of 1 approved claims (100.00%)"),
  ).toBeDefined();
  expect(
    screen.getByRole("img", {
      name: "Declined claims by policy wording category",
    }),
  ).toBeDefined();
  expect(screen.getByText("Baggage Delay: 1")).toBeDefined();
  expect(
    screen.getByText("Baggage Delay: 1 of 1 declined claims (100.00%)"),
  ).toBeDefined();
  expect(
    screen.getByRole("img", {
      name: "Referred claims by policy wording category",
    }),
  ).toBeDefined();
  expect(screen.getByText("Trip Delay: 2")).toBeDefined();
  expect(screen.getByText("Passport: 1")).toBeDefined();
  expect(
    screen.getByText("Trip Delay: 2 of 3 referred claims (66.67%)"),
  ).toBeDefined();

  fireEvent.click(screen.getByText("Decided (4)"));
  expect(screen.getByText("Trip Delay: 1")).toBeDefined();
  expect(screen.getByText("Baggage Delay: 1")).toBeDefined();
});

it("shows an error when the claims cannot be loaded", async () => {
  stubFetch({});
  render(<QueueView />);
  expect((await screen.findByRole("alert")).textContent).toContain("No route");
});

it("shows a collapsible current run with progress spinners", async () => {
  stubFetch({
    "GET /api/claims": queue,
    "GET /api/runs/current": {
      run_id: "RUN-1",
      status: "running",
      claim_cap: 3,
      summary: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      todos: [
        {
          claim_id: "CLM-1001",
          status: "in_progress",
          outcome: null,
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
        {
          claim_id: "CLM-1002",
          status: "done",
          outcome: "Approved",
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ],
    },
  });
  render(<QueueView />);

  expect(await screen.findByText("Current agent run")).toBeDefined();
  expect(
    screen.getByRole("status", { name: "CLM-1001 is in progress" }),
  ).toBeDefined();
  const section = screen.getByText("Current agent run").closest("details");
  if (!(section instanceof HTMLDetailsElement)) {
    throw new Error("Current run details section was not rendered");
  }
  expect(section.open).toBe(true);

  fireEvent.click(screen.getByText("Current agent run"));
  expect(section.open).toBe(false);
});

it("prevents starting another dispatch while a run is active", async () => {
  stubFetch({
    "GET /api/claims": queue,
    "GET /api/runs/current": {
      run_id: "RUN-1",
      status: "running",
      claim_cap: 3,
      summary: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      todos: [],
    },
  });
  render(<QueueView />);

  const startButton: HTMLButtonElement = await screen.findByRole("button", {
    name: "Start dispatch",
  });
  await waitFor(() => {
    expect(startButton.disabled).toBe(true);
  });
});

it("shows bulk retry when failed claims are present", async () => {
  const fetchMock = stubFetch({
    "GET /api/claims": queue,
    "POST /api/claims/retry-failed": {
      status: "started",
      retried_count: 1,
      run_id: "RUN-2",
    },
  });
  render(<QueueView />);
  const retryButton: HTMLButtonElement = await screen.findByRole("button", {
    name: "Retry failed claims",
  });
  retryButton.click();
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Retry claims",
    }),
  );
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/retry-failed",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("resets active, decided and errored claims from the queue", async () => {
  const fetchMock = stubFetch({
    "GET /api/claims": queue,
    "POST /api/claims/reset": { reset_claim_ids: ["CLM-1004", "CLM-1007"] },
  });
  render(<QueueView />);

  const resetButton = await screen.findByRole("button", {
    name: "Reset active and completed",
  });
  resetButton.click();
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Reset claims",
    }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/reset",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ claim_ids: [] }),
      }),
    );
  });
});

it("asks for confirmation before starting a dispatch and can cancel", async () => {
  const fetchMock = stubFetch({
    "GET /api/claims": queue,
    "POST /api/dispatches": { run_id: "RUN-3" },
  });
  render(<QueueView />);

  fireEvent.click(
    await screen.findByRole("button", { name: "Start dispatch" }),
  );
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(fetchMock.mock.calls.some(([url]) => url.includes("dispatch"))).toBe(
    false,
  );
});
