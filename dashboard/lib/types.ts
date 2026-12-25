export type ClaimStatus =
  | "waiting"
  | "in_progress"
  | "waiting_for_sign_off"
  | "sent_back"
  | "decided"
  | "error";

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
  error_reason: string | null;
  attempt_count?: number;
  thread_id?: string | null;
}

export interface ClaimCustomerIdentity {
  claim_id: string;
  customer_id: string;
  customer_name: string | null;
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

export interface ClaimSource {
  source_id: number;
  claim_id: string;
  source: string;
  section_id: string;
  title: string;
  tool?: string;
  file?: string;
  system?: string;
  owner?: string;
  reviewed?: string;
  created_at: string;
}

export interface CalculationStep {
  step: string;
  amount: number;
}

export interface ClaimDecisionReview {
  review_id: string;
  decision: Decision;
  payout: number | null;
  reason: string | null;
  policy_section: string | null;
  decided_by: string | null;
  decided_at: string | null;
  handler_name: string;
  note: string;
  created_at: string;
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
  error_reason: string | null;
  events: ClaimEvent[];
  decision_history?: ClaimDecisionReview[];
  sources?: ClaimSource[];
  decided_by?: string | null;
  manual_version?: string | null;
  calculation?: CalculationStep[] | null;
  hold_source?: string | null;
  hold_reason?: string | null;
  sign_off_status?: "approved" | "rejected" | null;
  sign_off_note?: string | null;
  sign_off_requested_at?: string | null;
  dispatch_status?: string | null;
  evaluation_copy?: boolean;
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
  email: string;
  can_approve_over_limit: boolean;
}

export interface TextDocument {
  text: string;
}

export interface ConfigurationVersion {
  version: number;
  instructions: string;
  model: string;
  reasoning_effort: string;
  change_summary: string;
  proposed_by: string | null;
  approved_by: string | null;
  created_at: string;
  approved_at: string | null;
  is_current: boolean;
  diff: string | null;
}

export interface RecipeVersion {
  version: number;
  recipe: string;
  change_summary: string;
  proposed_by: string | null;
  approved_by: string | null;
  created_at: string;
  approved_at: string | null;
  is_current: boolean;
  diff: string | null;
}

export interface ModelOption {
  model: string;
  reasoning_efforts: string[];
  input_price: number;
  output_price: number;
}

export interface PlatformSettings {
  approval_limit: number;
  minimum_accuracy: number;
  minimum_grade: number;
  accuracy_noise: number;
  grade_noise: number;
  cost_noise: number;
  time_noise: number;
  accuracy_tolerance: number;
  grade_tolerance: number;
  cost_tolerance: number;
  time_tolerance: number;
  round_budget: number;
  evaluation_concurrency: number;
}

export interface SettingsAuditEntry {
  audit_id: number;
  setting_key: string;
  old_value: string | null;
  new_value: string;
  handler_id: string | null;
  changed_at: string;
}

export interface SettingsResponse {
  settings: PlatformSettings;
  models: ModelOption[];
  audit: SettingsAuditEntry[];
}

export type ImprovementRoundStatus =
  | "running"
  | "waiting_for_change_approval"
  | "evaluating"
  | "waiting_for_recipe_approval"
  | "finished"
  | "stopped"
  | "error";

export interface ImprovementRound {
  round_id: string;
  status: ImprovementRoundStatus;
  recipe_version: number;
  settings_snapshot: PlatformSettings;
  current_version: number;
  tried_version: number | null;
  reason: string | null;
  before_scores: Record<string, number>;
  after_scores: Record<string, number>;
  verdict: string | null;
  verdict_reason: string | null;
  cost: number;
  progress: string | null;
  error_reason: string | null;
  created_at: string;
  updated_at: string;
}

export type ImprovementProposalStatus = "pending" | "approved" | "rejected";

export interface ImprovementProposal {
  proposal_id: string;
  round_id: string;
  kind: "configuration" | "recipe";
  status: ImprovementProposalStatus;
  change_summary: string;
  instructions: string | null;
  recipe: string | null;
  model: string | null;
  reasoning_effort: string | null;
  diff: string | null;
  proposer_reason: string;
  handler_id: string | null;
  handler_reason: string | null;
  created_at: string;
  decided_at: string | null;
}

export interface RunStarted {
  claim_id: string;
  thread_id: string;
}

export type HarnessRunStatus =
  | "planned"
  | "running"
  | "paused"
  | "completed"
  | "failed"
  | "cancelled"
  | "stopped";

export type HarnessTodoStatus =
  "to_do" | "in_progress" | "done" | "left_for_handler" | "cancelled";

export interface HarnessTodo {
  claim_id: string;
  status: HarnessTodoStatus;
  outcome: string | null;
  created_at: string;
  updated_at: string;
}

export interface HarnessActivity {
  activity_id: number;
  run_id: string;
  claim_id: string | null;
  source: string;
  kind: string;
  message: string;
  created_at: string;
}

export interface HarnessRun {
  run_id: string;
  status: HarnessRunStatus;
  claim_cap: number;
  summary: string | null;
  created_at: string;
  updated_at: string;
  todos: HarnessTodo[];
}

export interface BreakerState {
  category: "backend" | "model";
  state: "closed" | "open" | "half_open";
  consecutive_failures: number;
  opened_at: string | null;
  reason: string | null;
  retry_after: string | null;
}

export interface DispatchResponse {
  status: string;
  run_id: string | null;
}

export type EvaluationSetLabel = "evaluation" | "held_out";

export type EvaluationStatus = "planned" | "running" | "completed" | "stopped";

export interface EvaluationMetric {
  decision_accuracy: number | null;
  accuracy: number | null;
  mistake_cost: number | null;
  straight_through_rate: number | null;
  model_cost_per_claim: number | null;
  time_per_claim: number | null;
  whole_run_time: number | null;
  average_grade: number | null;
  grade_coverage: number;
  judge_cost: number;
}

export interface EvaluationClaim {
  evaluation_id: string;
  copy_claim_id: string;
  source_claim_id: string;
  handler_decision: Decision;
  handler_payout: number;
  agent_decision: Decision | null;
  agent_payout: number | null;
  agent_reason: string | null;
  status: string;
  cost: number;
  duration_seconds: number;
  miss_classification: string | null;
  agent_section?: string | null;
  grade?: number | null;
  grade_letter?: string | null;
  same_grounds?: number | null;
  same_section?: number | null;
  judge_cost?: number;
}

export interface Evaluation {
  evaluation_id: string;
  set_label: string;
  concurrency: number;
  model: string;
  reasoning_effort: string;
  status: EvaluationStatus;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  summary: string | null;
  metrics: EvaluationMetric;
  claims: EvaluationClaim[];
  configuration_version: number;
}
