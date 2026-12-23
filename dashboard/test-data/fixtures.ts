import type {
  Claim,
  ClaimCustomerIdentity,
  ClaimSummary,
  ConfigurationVersion,
  Handler,
  ImprovementRound,
  PlatformSettings,
  RecipeVersion,
} from "../lib/types";

export const waitingClaim: ClaimSummary = {
  claim_id: "CLM-1001",
  claim_type: "trip_delay",
  summary: "Delayed flight",
  submitted_on: "2026-03-01",
  amount_claimed: 1250,
  status: "waiting",
  decision: null,
  payout: null,
  error_reason: null,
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
  claim_type: "baggage_delay",
  status: "decided",
  decision: "decline",
  payout: 0,
};

export const errorClaim: ClaimSummary = {
  ...waitingClaim,
  claim_id: "CLM-1007",
  status: "error",
  error_reason: "The inference provider timed out.",
};

export const queue: ClaimSummary[] = [
  waitingClaim,
  signOffClaim,
  decidedClaim,
  errorClaim,
];

export const customerIdentities: ClaimCustomerIdentity[] = [
  {
    claim_id: "CLM-1001",
    customer_id: "CUS-3001",
    customer_name: "Maya Patel",
  },
  { claim_id: "CLM-1003", customer_id: "CUS-3003", customer_name: "Alex Chen" },
  { claim_id: "CLM-1004", customer_id: "CUS-3004", customer_name: null },
];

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
    error_reason: summary.error_reason,
    sources: [],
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
    email: "dana.whitfield@undercover.example",
    can_approve_over_limit: true,
  },
  {
    handler_id: "HND-2",
    name: "Sam Reed",
    role: "Handler",
    email: "sam.reed@undercover.example",
    can_approve_over_limit: false,
  },
];

export const platformSettings: PlatformSettings = {
  approval_limit: 1000,
  minimum_accuracy: 0.8,
  minimum_grade: 2,
  accuracy_noise: 0.02,
  grade_noise: 0.1,
  cost_noise: 0.001,
  time_noise: 1,
  accuracy_tolerance: 0.02,
  grade_tolerance: 0.1,
  cost_tolerance: 0.001,
  time_tolerance: 1,
  round_budget: 5,
  evaluation_concurrency: 5,
};

export function improvementRound(
  overrides: Partial<ImprovementRound> = {},
): ImprovementRound {
  return {
    round_id: "RND-1",
    status: "finished",
    recipe_version: 1,
    settings_snapshot: platformSettings,
    current_version: 1,
    tried_version: 2,
    reason: "Improve",
    before_scores: {},
    after_scores: {},
    verdict: null,
    verdict_reason: null,
    cost: 0.25,
    progress: null,
    error_reason: null,
    created_at: "2026-03-01T10:00:00Z",
    updated_at: "2026-03-01T11:00:00Z",
    ...overrides,
  };
}

export function configurationVersion(
  overrides: Partial<ConfigurationVersion> = {},
): ConfigurationVersion {
  return {
    version: 1,
    instructions: "Decide claims fairly.",
    model: "openai/gpt-4o-mini",
    reasoning_effort: "medium",
    change_summary: "Initial version",
    proposed_by: null,
    approved_by: null,
    created_at: "2026-03-01T09:00:00Z",
    approved_at: "2026-03-01T09:00:00Z",
    is_current: true,
    diff: null,
    ...overrides,
  };
}

export function recipeVersion(
  overrides: Partial<RecipeVersion> = {},
): RecipeVersion {
  return {
    version: 1,
    recipe: "Find mistakes, propose a change, evaluate it.",
    change_summary: "Initial version",
    proposed_by: null,
    approved_by: null,
    created_at: "2026-03-01T09:00:00Z",
    approved_at: "2026-03-01T09:00:00Z",
    is_current: true,
    diff: null,
    ...overrides,
  };
}
