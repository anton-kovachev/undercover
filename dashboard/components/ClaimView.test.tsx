import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import {
  decidedClaim,
  fullClaim,
  handlers,
  signOffClaim,
  waitingClaim,
} from "../test-data/fixtures";
import { stubFetch } from "../test-data/fakeFetch";
import { ClaimView } from "./ClaimView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const reference = {
  "GET /api/policies/POL-2001": {
    policy_id: "POL-2001",
    plan: { plan: "premium", name: "Premium", deductible: 50 },
    add_ons: [{ add_on: "A", name: "Electronics", effect: "x" }],
    purchased_on: "2026-01-01",
    trip: {
      destination: "Lisbon",
      departs_on: "2026-02-18",
      returns_on: "2026-02-25",
    },
    status: "active",
  },
  "GET /api/customers/CUS-3001/claim-history": [],
  "GET /api/handlers": handlers,
};

it("shows a waiting claim in full and runs the agent", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": fullClaim(waitingClaim),
    "POST /api/claims/CLM-1001/run": { claim_id: "CLM-1001", thread_id: "t" },
  });
  render(<ClaimView claimId="CLM-1001" />);
  expect(await screen.findByText("The flight was delayed.")).toBeDefined();
  expect(await screen.findByText(/Premium plan/)).toBeDefined();
  expect(screen.getByText("No decision yet.")).toBeDefined();
  expect(screen.getByText("No earlier claims.")).toBeDefined();
  fireEvent.click(await screen.findByText("Run agent"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1001/run",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("shows the error when the agent cannot start", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": fullClaim(waitingClaim),
    "POST /api/claims/CLM-1001/run": new Error("Already running"),
  });
  render(<ClaimView claimId="CLM-1001" />);
  fireEvent.click(await screen.findByText("Run agent"));
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Already running",
  );
});

it("signs off and pays a claim waiting for sign-off", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": {},
    "POST /api/claims/CLM-1003/payment": {},
  });
  render(<ClaimView claimId="CLM-1003" />);
  expect(await screen.findByText("Sign off and pay")).toBeDefined();
  expect(screen.queryByText("Sam Reed")).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), {
    target: { value: "HND-1" },
  });
  fireEvent.click(screen.getByText("Sign off and pay"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1003/payment",
      expect.objectContaining({ body: JSON.stringify({ amount: 3750 }) }),
    );
  });
});

it("shows the error when sign-off is refused", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": new Error("Handler cannot sign off"),
  });
  render(<ClaimView claimId="CLM-1003" />);
  fireEvent.click(await screen.findByText("Sign off and pay"));
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Handler cannot sign off",
  );
});

it("shows the decision, sign-off and payment of a decided claim", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1004": {
      ...fullClaim(decidedClaim),
      signed_off_by: "HND-1",
      paid_amount: 0.5,
    },
  });
  render(<ClaimView claimId="CLM-1004" />);
  expect(await screen.findByText("Covered by the wording.")).toBeDefined();
  expect(screen.getByText("$0.50 paid")).toBeDefined();
  expect(screen.getByText("Dana Whitfield")).toBeDefined();
  expect(screen.queryByText("Run agent")).toBeNull();
});

it("shows an unsigned and unpaid decision", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1004": fullClaim(decidedClaim),
  });
  render(<ClaimView claimId="CLM-1004" />);
  expect(await screen.findByText("Not signed off")).toBeDefined();
  expect(screen.getByText("Not paid")).toBeDefined();
});

it("keeps polling while the agent works", async () => {
  const running = {
    ...fullClaim(waitingClaim),
    status: "in_progress" as const,
  };
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": running,
  });
  render(<ClaimView claimId="CLM-1001" />);
  await waitFor(
    () => {
      const loads = fetchMock.mock.calls.filter(
        ([url]) => url === "/api/claims/CLM-1001",
      );
      expect(loads.length).toBeGreaterThan(1);
    },
    { timeout: 4000 },
  );
});

it("shows an error for a claim that cannot be loaded", async () => {
  stubFetch({});
  render(<ClaimView claimId="CLM-9999" />);
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Could not load",
  );
});
