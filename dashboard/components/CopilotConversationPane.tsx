"use client";

import Link from "next/link";
import type {
  CopilotConfirmation,
  CopilotConversationDetail,
  CopilotHandlerIdentity,
  CopilotStep,
  CopilotTurn,
} from "../lib/copilotTypes";
import { CopilotMarkdown } from "./CopilotMarkdown";
import { CopilotStepCard } from "./CopilotStepCard";

const SUGGESTIONS = [
  "What needs me today?",
  "Show the latest dispatch.",
  "How are we doing against our goals?",
];

function firstName(name: string | undefined): string {
  return name?.trim().split(/\s+/)[0] ?? "there";
}

function currency(amount: number): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  }).format(amount);
}

function statusTitle(status: string): string {
  switch (status) {
    case "failed":
      return "Could not complete";
    case "stopped":
    case "stale":
      return "Stopped";
    default:
      return status.replaceAll("_", " ");
  }
}

function statusDescription(turn: CopilotTurn): string {
  if (turn.error) {
    return turn.error;
  }
  if (turn.status === "failed") {
    return "The Copilot could not complete that request. You can try again.";
  }
  return "This turn stopped before it finished. You can continue with a new message.";
}

function TurnCard({
  turn,
  steps,
  workingElapsed,
}: Readonly<{
  turn: CopilotTurn;
  steps: CopilotStep[];
  workingElapsed: number;
}>) {
  return (
    <article className="copilot-turn" key={turn.turn_id}>
      <div className="copilot-user-message">{turn.user_message}</div>
      <div className="copilot-assistant-message">
        {steps.length > 0 && (
          <div className="copilot-step-list" aria-label="Copilot work">
            {steps.map((step) => (
              <CopilotStepCard key={step.step_id} step={step} />
            ))}
          </div>
        )}
        {turn.status === "working" && (
          <p className="copilot-working" role="status">
            <span className="loading-spinner" aria-hidden="true" />
            Working · {workingElapsed}s
          </p>
        )}
        {turn.status === "done" && turn.assistant_answer && (
          <>
            <CopilotMarkdown content={turn.assistant_answer} />
            <p className="copilot-usage">
              {turn.model_calls} model{" "}
              {turn.model_calls === 1 ? "call" : "calls"}
              {" · "}
              {currency(turn.cost)}
              {" · "}
              {turn.duration_seconds.toFixed(1)} seconds
            </p>
          </>
        )}
        {(turn.status === "failed" ||
          turn.status === "stopped" ||
          turn.status === "stale") && (
          <div className={`copilot-turn-status status-${turn.status}`}>
            <strong>{statusTitle(turn.status)}</strong>
            <p>{statusDescription(turn)}</p>
            {turn.assistant_answer && (
              <CopilotMarkdown content={turn.assistant_answer} />
            )}
          </div>
        )}
      </div>
    </article>
  );
}

function ConfirmationCard({
  confirmation,
  answering,
  onAnswer,
}: Readonly<{
  confirmation: CopilotConfirmation;
  answering: string | null;
  onAnswer: (confirmation: CopilotConfirmation, accepted: boolean) => void;
}>) {
  const pending = confirmation.status === "pending";
  let resolution = "This confirmation is no longer active.";
  if (confirmation.status === "confirmed") {
    resolution = "Sign-off was confirmed.";
  } else if (confirmation.status === "cancelled") {
    resolution = "No sign-off was made.";
  }

  return (
    <section
      className={`copilot-confirmation ${pending ? "" : "is-resolved"}`}
      aria-label="Sign-off confirmation"
    >
      <div className="copilot-confirmation-heading">
        <span aria-hidden="true">✓</span>
        <h3>
          {pending ? "Review sign-off" : `Confirmation ${confirmation.status}`}
        </h3>
      </div>
      <dl>
        <dt>Claim</dt>
        <dd>
          <Link href={`/claims/${encodeURIComponent(confirmation.claim_id)}`}>
            {confirmation.claim_id}
          </Link>
        </dd>
        <dt>Customer</dt>
        <dd>{confirmation.customer_name}</dd>
        <dt>Amount</dt>
        <dd>{currency(confirmation.amount)}</dd>
        <dt>Agent reason</dt>
        <dd>{confirmation.reason}</dd>
      </dl>
      {pending && (
        <div className="copilot-confirmation-actions">
          <button
            type="button"
            className="primary"
            disabled={answering !== null}
            onClick={() => {
              onAnswer(confirmation, true);
            }}
          >
            {answering === confirmation.confirmation_id
              ? "Sending…"
              : "Sign off and pay"}
          </button>
          <button
            type="button"
            disabled={answering !== null}
            onClick={() => {
              onAnswer(confirmation, false);
            }}
          >
            Cancel
          </button>
        </div>
      )}
      {!pending && <p className="copilot-confirmation-result">{resolution}</p>}
    </section>
  );
}

export function CopilotConversationPane({
  selectedId,
  detail,
  steps,
  identity,
  loading,
  workingElapsed,
  waitingTurn,
  confirmation,
  answering,
  suggestionsDisabled,
  error,
  onAnswer,
  onSuggestion,
}: Readonly<{
  selectedId: string | null;
  detail: CopilotConversationDetail | null;
  steps: Record<string, CopilotStep[]>;
  identity: CopilotHandlerIdentity | null;
  loading: boolean;
  workingElapsed: number;
  waitingTurn: boolean;
  confirmation: CopilotConfirmation | null;
  answering: string | null;
  suggestionsDisabled: boolean;
  error: string | null;
  onAnswer: (confirmation: CopilotConfirmation, accepted: boolean) => void;
  onSuggestion: (message: string) => void;
}>) {
  return (
    <div className="copilot-conversation" aria-live="polite">
      {loading && <p className="copilot-muted">Restoring conversation…</p>}
      {!selectedId && (
        <section className="copilot-empty">
          <h3>Hello, {firstName(identity?.name)}.</h3>
          <p>What would you like to work on?</p>
          <div className="copilot-suggestions">
            {SUGGESTIONS.map((suggestion) => (
              <button
                key={suggestion}
                type="button"
                disabled={loading || suggestionsDisabled}
                onClick={() => {
                  onSuggestion(suggestion);
                }}
              >
                {suggestion}
              </button>
            ))}
          </div>
        </section>
      )}
      {(detail?.turns ?? []).map((turn) => (
        <TurnCard
          key={turn.turn_id}
          turn={turn}
          steps={steps[turn.turn_id] ?? []}
          workingElapsed={workingElapsed}
        />
      ))}
      {confirmation && (
        <ConfirmationCard
          confirmation={confirmation}
          answering={answering}
          onAnswer={onAnswer}
        />
      )}
      {waitingTurn && !confirmation && (
        <section
          className="copilot-confirmation-unavailable"
          aria-label="Confirmation unavailable"
          role="status"
        >
          <strong>Confirmation unavailable</strong>
          <p>
            {identity?.can_approve_over_limit
              ? "This confirmation is no longer current. The claim may have changed, so no payment action is available."
              : "Your current permissions do not allow this sign-off. No payment action is available."}
          </p>
          <p>
            The conversation is still waiting for a confirmation. Contact an
            administrator to continue.
          </p>
        </section>
      )}
      {error && (
        <p className="copilot-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
