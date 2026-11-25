"use client";

import { api } from "../lib/api";
import type { BreakerState } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { useState } from "react";
import { useConfirmDialog } from "./useConfirmDialog";

const TODO_LABELS = {
  to_do: "To do",
  in_progress: "In progress",
  done: "Done",
  left_for_handler: "Left for a handler",
  cancelled: "Cancelled",
} as const;

const DEPENDENCY_LABELS = {
  backend: "the UnderCover backend",
  model: "the AI model provider",
} as const;

const keepWatchingBreakers = (breakers: BreakerState[]) =>
  breakers.some((breaker) => breaker.state !== "closed");

function breakerOutlook(breaker: BreakerState): string {
  if (breaker.state === "half_open") {
    return "; the agent is testing it with one claim.";
  }
  if (breaker.retry_after) {
    return `; it will be tried again after ${new Date(breaker.retry_after).toLocaleTimeString()}.`;
  }
  return ".";
}

export function HarnessRunView() {
  const { data: breakers } = useFetch(api.listBreakers, keepWatchingBreakers);
  const tripped = (breakers ?? []).filter((item) => item.state !== "closed");
  const {
    data: run,
    error,
    reload,
  } = useFetch(api.getCurrentRun, (current) => current.status === "running");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const { ask, dialog } = useConfirmDialog();

  if (error?.includes("404")) {
    return null;
  }
  if (error) {
    return <p role="alert">Could not load the current run: {error}</p>;
  }
  if (!run) {
    return <p>Loading current run</p>;
  }

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
    } catch (failure) {
      setActionError(
        failure instanceof Error ? failure.message : "Run action failed",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="panel current-run" open>
      <summary id="current-run">
        <span className="current-run-title">Current agent run</span>
        <span className="current-run-status">
          {run.status.replaceAll("_", " ")}
        </span>
      </summary>
      <div className="current-run-content">
        <p className="current-run-meta">
          Working up to {run.claim_cap} claims.
        </p>
        {run.summary && <p>{run.summary}</p>}
        {tripped.map((breaker) => (
          <p className="breaker-notice" key={breaker.category} role="status">
            New work is paused because {DEPENDENCY_LABELS[breaker.category]} is
            not responding
            {breakerOutlook(breaker)}
            {breaker.reason && ` Last error: ${breaker.reason}`}
          </p>
        ))}
        {run.status === "running" && (
          <div className="run-controls">
            <button
              className="secondary"
              disabled={busy}
              onClick={() => {
                ask(
                  {
                    title: "Pause the run?",
                    message:
                      "Claims already in progress finish; no new claims start until you resume.",
                    confirmLabel: "Pause run",
                  },
                  () => void act(() => api.pauseRun(run.run_id)),
                );
              }}
              type="button"
            >
              {busy ? "Pausing..." : "Pause run"}
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() => {
                ask(
                  {
                    title: "Cancel the run?",
                    message: "The run stops and no more claims are started.",
                    confirmLabel: "Cancel run",
                  },
                  () => void act(() => api.cancelRun(run.run_id)),
                );
              }}
              type="button"
            >
              {busy ? "Cancelling..." : "Cancel run"}
            </button>
          </div>
        )}
        {run.status === "paused" && (
          <div className="run-controls">
            <button
              className="primary"
              disabled={busy}
              onClick={() => {
                ask(
                  {
                    title: "Resume the run?",
                    message: `The agent continues with up to ${String(run.claim_cap)} claims at a time.`,
                    confirmLabel: "Resume run",
                  },
                  () =>
                    void act(() => api.resumeRun(run.run_id, run.claim_cap)),
                );
              }}
              type="button"
            >
              {busy ? "Resuming..." : "Resume run"}
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() => {
                ask(
                  {
                    title: "Cancel the run?",
                    message: "The run stops and no more claims are started.",
                    confirmLabel: "Cancel run",
                  },
                  () => void act(() => api.cancelRun(run.run_id)),
                );
              }}
              type="button"
            >
              {busy ? "Cancelling..." : "Cancel run"}
            </button>
          </div>
        )}
        {actionError && <p role="alert">{actionError}</p>}
        {dialog}
        <ol className="run-todos">
          {run.todos.map((todo) => (
            <li className="run-todo" key={todo.claim_id}>
              <span className="run-todo-label">
                <a href={`/claims/${todo.claim_id}`}>{todo.claim_id}</a>
                <span>{TODO_LABELS[todo.status]}</span>
              </span>
              {todo.status === "in_progress" && (
                <span
                  aria-label={`${todo.claim_id} is in progress`}
                  className="todo-spinner"
                  role="status"
                />
              )}
              {todo.outcome && (
                <span className="run-todo-outcome">{todo.outcome}</span>
              )}
            </li>
          ))}
        </ol>
      </div>
    </details>
  );
}
