import type { ClaimStatus, Decision } from "./types";

const money = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});

export function formatMoney(amount: number): string {
  return money.format(amount);
}

export const STATUS_ORDER: ClaimStatus[] = [
  "waiting",
  "in_progress",
  "waiting_for_sign_off",
  "sent_back",
  "decided",
  "error",
];

const STATUS_LABELS: Record<ClaimStatus, string> = {
  waiting: "Waiting",
  in_progress: "In progress",
  waiting_for_sign_off: "Waiting for sign-off",
  sent_back: "Sent back",
  decided: "Decided",
  error: "Error",
};

export function statusLabel(status: ClaimStatus): string {
  return STATUS_LABELS[status];
}

const DECISION_LABELS: Record<Decision, string> = {
  approve: "Approved",
  decline: "Declined",
  refer: "Referred",
};

export function decisionLabel(decision: Decision): string {
  return DECISION_LABELS[decision];
}

export function formatClaimType(type: string): string {
  const text = type.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const POLICY_WORDING_CATEGORIES: Record<string, string> = {
  trip_cancellation: "Cancellation and Interruption",
  trip_interruption: "Cancellation and Interruption",
  trip_delay: "Trip Delay",
  baggage_delay: "Baggage Delay",
  baggage: "Baggage",
  passport: "Passport",
  emergency_medical: "Emergency Medical",
};

export function policyWordingCategory(claimType: string): string {
  return POLICY_WORDING_CATEGORIES[claimType] ?? formatClaimType(claimType);
}
