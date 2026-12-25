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
  decidedClaim,
  errorClaim,
  fullClaim,
  handlers,
  signOffClaim,
  waitingClaim,
} from "../test-data/fixtures";
import { stubFetch } from "../test-data/fakeFetch";
import { ClaimView } from "./ClaimView";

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

const reference = {
  ...Object.fromEntries(
    ["CLM-1001", "CLM-1003", "CLM-1004", "CLM-1007"].map((claimId) => [
      `GET /api/claims/${claimId}/customer-identity`,
      {
        claim_id: claimId,
        customer_id: "CUS-3001",
        customer_name: "Maya Patel",
      },
    ]),
  ),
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
  expect(await screen.findByText("Maya Patel")).toBeDefined();
  expect(screen.getByText("CUS-3001")).toBeDefined();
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

it("shows a sent-back decision and explains recovery by the next dispatch", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": {
      ...fullClaim(signOffClaim),
      status: "sent_back",
      decision: null,
      decision_history: [
        {
          review_id: "review-1",
          decision: "approve",
          payout: 1250,
          reason: "Original decision",
          policy_section: "Section 3",
          handler_name: "Dana Whitfield",
          note: "Check the hotel limit.",
          created_at: "2026-03-01T10:00:00Z",
        },
      ],
    },
  });
  render(<ClaimView claimId="CLM-1003" />);
  expect(await screen.findByText("Sent back")).toBeDefined();
  expect(screen.getByText(/next dispatch will pick it up/)).toBeDefined();
  expect(screen.getByText(/Approved — \$1,250.00/)).toBeDefined();
  expect(screen.getByText("Check the hotel limit.")).toBeDefined();
  expect(screen.queryByText("Approve and pay")).toBeNull();
});

it("shows an unavailable name on an evaluation copy", async () => {
  const id = "EVAL-COPY-1";
  stubFetch({
    ...reference,
    [`GET /api/claims/${id}`]: {
      ...fullClaim(waitingClaim),
      claim_id: id,
      evaluation_copy: true,
    },
    [`GET /api/claims/${id}/customer-identity`]: {
      claim_id: id,
      customer_id: "CUS-3001",
      customer_name: null,
    },
  });
  render(<ClaimView claimId={id} />);
  expect(await screen.findByText("Name unavailable")).toBeDefined();
  expect(screen.getByText("CUS-3001")).toBeDefined();
  expect(screen.getByText("The flight was delayed.")).toBeDefined();
});

it("keeps the claim usable when the identity request fails", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": fullClaim(waitingClaim),
    "GET /api/claims/CLM-1001/customer-identity": new Error(
      "Identity unavailable",
    ),
  });
  render(<ClaimView claimId="CLM-1001" />);
  expect(
    await screen.findByText(/Could not load customer details/),
  ).toBeDefined();
  expect(screen.getByText("CUS-3001")).toBeDefined();
  expect(screen.getByText("Run agent")).toBeDefined();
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

it("shows an error reason and retries a failed claim", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1007": fullClaim(errorClaim),
    "POST /api/claims/CLM-1007/retry": {
      claim_id: "CLM-1007",
      thread_id: "retry-thread",
    },
  });
  render(<ClaimView claimId="CLM-1007" />);
  expect(
    await screen.findByTitle("The inference provider timed out."),
  ).toBeDefined();
  fireEvent.click(screen.getByText("Retry claim"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1007/retry",
      expect.objectContaining({ method: "POST" }),
    );
  });
  expect(screen.getByText("Failure details")).toBeDefined();
  expect(screen.getByText("The inference provider timed out.")).toBeDefined();
});

it("shows the policy and manual sections the agent read for a claim", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": {
      ...fullClaim(waitingClaim),
      sources: [
        {
          source_id: 1,
          claim_id: "CLM-1001",
          source: "wording",
          section_id: "3-trip-delay",
          title: "3. Trip Delay",
          created_at: "2026-03-01T10:00:00Z",
        },
      ],
    },
  });
  render(<ClaimView claimId="CLM-1001" />);
  expect(await screen.findByText("Context used")).toBeDefined();
  expect(screen.getByText("3. Trip Delay")).toBeDefined();
  expect(screen.getByText("(Policy wording)")).toBeDefined();
});

it("attributes a context lookup to its file, system, owner and review date", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": {
      ...fullClaim(waitingClaim),
      sources: [
        {
          source_id: 2,
          claim_id: "CLM-1001",
          source: "plans.yaml",
          section_id: "gold",
          title: "get_plan: gold",
          tool: "get_plan",
          file: "plans.yaml",
          system: "Policy admin",
          owner: "Product",
          reviewed: "2026-02-01",
          created_at: "2026-03-01T10:00:00Z",
        },
      ],
    },
  });
  render(<ClaimView claimId="CLM-1001" />);
  expect(
    await screen.findByText(
      "(plans.yaml, system: Policy admin, owner: Product, reviewed: 2026-02-01)",
    ),
  ).toBeDefined();
});

it("shows the maker, manual version, calculation and a gateway refusal", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1001": {
      ...fullClaim(waitingClaim),
      decision: "approve",
      payout: 350,
      reason: "Covered.",
      policy_section: "Section 3",
      status: "waiting_for_sign_off",
      decided_by: "UnderCover Agent v1",
      manual_version: "2026.2",
      calculation: [{ step: "Expense less deductible", amount: 350 }],
      hold_source: "gateway",
      hold_reason: "Tool Execution Denied",
    },
  });
  render(<ClaimView claimId="CLM-1001" />);
  expect(await screen.findByText("UnderCover Agent v1")).toBeDefined();
  expect(screen.getByText("2026.2")).toBeDefined();
  expect(screen.getByText(/Expense less deductible/)).toBeDefined();
  expect(screen.getByText(/Gateway refused the payment/)).toBeDefined();
});

it("signs off and pays a claim waiting for sign-off", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": {
      ...fullClaim(signOffClaim),
      status: "decided",
      paid_amount: 3750,
    },
  });
  render(<ClaimView claimId="CLM-1003" />);
  expect(await screen.findByText("Approve and pay")).toBeDefined();
  expect(screen.queryByText("Sam Reed")).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), {
    target: { value: "HND-1" },
  });
  fireEvent.click(screen.getByText("Approve and pay"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1003/sign-off",
      expect.objectContaining({
        body: JSON.stringify({ handler_id: "HND-1" }),
      }),
    );
  });
  expect(
    fetchMock.mock.calls.some(
      ([url]) => url === "/api/claims/CLM-1003/payment",
    ),
  ).toBe(false);
});

it("rejects a sign-off with feedback for agent review", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/reject-sign-off": {
      ...fullClaim({ ...signOffClaim, status: "in_progress" }),
    },
  });
  render(<ClaimView claimId="CLM-1003" />);
  expect(await screen.findByText("Send back for review")).toBeDefined();
  fireEvent.change(screen.getByLabelText(/Send-back note/), {
    target: { value: "Please review the hotel limit." },
  });
  fireEvent.click(screen.getByText("Send back for review"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1003/reject-sign-off",
      expect.objectContaining({
        body: JSON.stringify({
          handler_id: "HND-1",
          note: "Please review the hotel limit.",
        }),
      }),
    );
  });
});

it("lets the durable agent pay after an approved sign-off", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": {
      ...fullClaim({ ...signOffClaim, status: "in_progress" }),
    },
  });
  render(<ClaimView claimId="CLM-1003" />);
  fireEvent.click(await screen.findByText("Approve and pay"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1003/sign-off",
      expect.objectContaining({ method: "POST" }),
    );
  });
  expect(
    fetchMock.mock.calls.some(
      ([url]) => url === "/api/claims/CLM-1003/payment",
    ),
  ).toBe(false);
});

it("shows the error when sign-off is refused", async () => {
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": new Error("Handler cannot sign off"),
  });
  render(<ClaimView claimId="CLM-1003" />);
  fireEvent.click(await screen.findByText("Approve and pay"));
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

it("resets a decided claim to its initial state", async () => {
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1004": fullClaim(decidedClaim),
    "POST /api/claims/CLM-1004/reset": fullClaim(waitingClaim),
  });
  render(<ClaimView claimId="CLM-1004" />);

  fireEvent.click(await screen.findByText("Reset claim"));
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Reset claim",
    }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1004/reset",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("offers reset for a claim that is in progress", async () => {
  const activeClaim = {
    ...waitingClaim,
    claim_id: "CLM-1004",
    status: "in_progress" as const,
  };
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1004": fullClaim(activeClaim),
    "POST /api/claims/CLM-1004/reset": fullClaim(waitingClaim),
  });
  render(<ClaimView claimId="CLM-1004" />);

  fireEvent.click(await screen.findByText("Reset claim"));
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Reset claim",
    }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1004/reset",
      expect.objectContaining({ method: "POST" }),
    );
  });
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

it("signs off as the signed-in handler without a handler list", async () => {
  auth.configured = true;
  auth.session = { user: { email: "Dana.Whitfield@undercover.example" } };
  const fetchMock = stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
    "POST /api/claims/CLM-1003/sign-off": {
      ...signOffClaim,
      status: "decided",
    },
    "POST /api/claims/CLM-1003/payment": {},
  });
  render(<ClaimView claimId="CLM-1003" />);

  expect(
    await screen.findByText("Signing off as Dana Whitfield"),
  ).toBeDefined();
  expect(screen.queryByLabelText("Handler")).toBeNull();
  fireEvent.click(screen.getByText("Approve and pay"));

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1003/sign-off",
      expect.objectContaining({
        body: JSON.stringify({ handler_id: "HND-1" }),
      }),
    );
  });
});

it("tells a handler who cannot sign off over the limit why the action is off", async () => {
  auth.configured = true;
  auth.session = { user: { email: "sam.reed@undercover.example" } };
  stubFetch({
    ...reference,
    "GET /api/claims/CLM-1003": fullClaim(signOffClaim),
  });
  render(<ClaimView claimId="CLM-1003" />);

  const notice = await screen.findByText(/You cannot approve or reject/);
  expect(notice.textContent).toContain("Sam Reed cannot sign off payouts");
  const approve: HTMLButtonElement = screen.getByText("Approve and pay");
  expect(approve.disabled).toBe(true);
});

it("shows the agent's reasoning in a collapsible block", async () => {
  const withReasoning = {
    ...fullClaim(waitingClaim),
    events: [
      {
        event_id: 1,
        claim_id: waitingClaim.claim_id,
        kind: "agent_reasoning",
        message: "Read the coverage terms first.",
        created_at: "2026-01-01T00:00:00Z",
      },
    ],
  };
  stubFetch({
    "GET /api/handlers": handlers,
    [`GET /api/claims/${waitingClaim.claim_id}`]: withReasoning,
  });
  render(<ClaimView claimId={waitingClaim.claim_id} />);

  const summary = await screen.findByText("Show reasoning");
  expect(summary.closest("details")).not.toBeNull();
  expect(screen.getByText("Read the coverage terms first.")).toBeDefined();
});
