export type ClaimStatus =
  "waiting" | "in_progress" | "waiting_for_sign_off" | "decided";

export type Decision = "approve" | "decline" | "refer";

export interface ClaimEvent {
  event_id: number;
  claim_id: string;
  kind: string;
  message: string;
  created_at: string;
}

export interface ClaimSummary {
  claim_id: string;
  claim_type: string;
  summary: string;
  submitted_on: string;
  amount_claimed: number;
  status: ClaimStatus;
  decision: Decision | null;
  payout: number | null;
}

export interface ClaimItem {
  description: string;
  category: string;
  amount: number;
}

export interface ClaimDocument {
  name: string;
  type: string;
  content: string;
}

export interface Claim extends ClaimSummary {
  policy_id: string;
  customer_id: string;
  incident_date: string;
  incident_location: string;
  story: string;
  items: ClaimItem[];
  documents: ClaimDocument[];
  reason: string | null;
  policy_section: string | null;
  decided_at: string | null;
  signed_off_by: string | null;
  signed_off_at: string | null;
  paid_amount: number | null;
  paid_at: string | null;
  events: ClaimEvent[];
}

export interface Plan {
  plan: string;
  name: string;
  deductible: number;
}

export interface AddOn {
  add_on: string;
  name: string;
  effect: string;
}

export interface PolicyDetail {
  policy_id: string;
  plan: Plan;
  add_ons: AddOn[];
  purchased_on: string;
  trip: { destination: string; departs_on: string; returns_on: string };
  status: string;
}

export interface ClaimHistoryEntry {
  claim_id: string;
  filed_on: string;
  claim_type: string;
  summary: string;
  outcome: string;
  amount_paid: number;
}

export interface Handler {
  handler_id: string;
  name: string;
  role: string;
  can_approve_over_limit: boolean;
}

export interface TextDocument {
  text: string;
}

export interface RunStarted {
  claim_id: string;
  thread_id: string;
}
