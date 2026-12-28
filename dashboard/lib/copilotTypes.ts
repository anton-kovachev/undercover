export type CopilotTurnStatus =
  | "working"
  | "waiting_for_confirmation"
  | "done"
  | "failed"
  | "stopped"
  | "stale"
  | (string & {});

export type CopilotStepStatus =
  "working" | "done" | "refused" | "failed" | (string & {});

export type CopilotConfirmationStatus =
  "pending" | "confirmed" | "cancelled" | "stale" | (string & {});

export interface CopilotHandlerIdentity {
  handler_id: string;
  name: string;
  can_approve_over_limit: boolean;
}

export interface CopilotConversation {
  conversation_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface CopilotTurn {
  turn_id: string;
  conversation_id: string;
  user_message: string;
  assistant_answer: string;
  status: CopilotTurnStatus;
  started_at: string;
  completed_at: string | null;
  model_calls: number;
  cost: number;
  duration_seconds: number;
  error: string | null;
}

export interface CopilotStep {
  step_id: string;
  turn_id: string;
  sequence_number: number;
  category: string;
  name: string;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  status: CopilotStepStatus;
  started_at: string;
  completed_at: string | null;
  duration_seconds: number;
  error: string | null;
}

export interface CopilotConfirmation {
  confirmation_id: string;
  conversation_id: string;
  turn_id: string;
  claim_id: string;
  customer_name: string;
  amount: number;
  reason: string;
  status: CopilotConfirmationStatus;
  answer: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface CopilotConversationDetail extends CopilotConversation {
  turns: CopilotTurn[];
  confirmations: CopilotConfirmation[];
}
