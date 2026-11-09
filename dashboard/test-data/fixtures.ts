import type { Claim, ClaimSummary, Handler } from "../lib/types";

export const waitingClaim: ClaimSummary = {
  claim_id: "CLM-1001",
  claim_type: "trip_delay",
  summary: "Delayed flight",
  submitted_on: "2026-03-01",
  amount_claimed: 1250,
  status: "waiting",
  decision: null,
  payout: null,
};

export const signOffClaim: ClaimSummary = {
  ...waitingClaim,
  claim_id: "CLM-1003",
  status: "waiting_for_sign_off",
  decision: "approve",
  payout: 3750,
};

export const decidedClaim: ClaimSummary = {
  ...waitingClaim,
  claim_id: "CLM-1004",
  status: "decided",
  decision: "decline",
  payout: 0,
};

export const queue: ClaimSummary[] = [waitingClaim, signOffClaim, decidedClaim];

export function fullClaim(summary: ClaimSummary): Claim {
  return {
    ...summary,
    policy_id: "POL-2001",
    customer_id: "CUS-3001",
    incident_date: "2026-02-20",
    incident_location: "Lisbon",
    story: "The flight was delayed.",
    items: [{ description: "Hotel", category: "lodging", amount: 300 }],
    documents: [
      { name: "receipt.txt", type: "receipt", content: "Hotel $300" },
    ],
    reason: summary.decision ? "Covered by the wording." : null,
    policy_section: summary.decision ? "Section 3" : null,
    decided_at: null,
    signed_off_by: null,
    signed_off_at: null,
    paid_amount: null,
    paid_at: null,
    events: [
      {
        event_id: 1,
        claim_id: summary.claim_id,
        kind: "tool_call",
        message: "get_claim({})",
        created_at: "2026-03-01T10:00:00Z",
      },
    ],
  };
}

export const handlers: Handler[] = [
  {
    handler_id: "HND-1",
    name: "Dana Whitfield",
    role: "Senior handler",
    can_approve_over_limit: true,
  },
  {
    handler_id: "HND-2",
    name: "Sam Reed",
    role: "Handler",
    can_approve_over_limit: false,
  },
];
