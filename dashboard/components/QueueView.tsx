"use client";

import { useState } from "react";
import { api } from "../lib/api";
import { STATUS_ORDER, statusLabel } from "../lib/format";
import type { ClaimStatus, ClaimSummary } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { ClaimTable } from "./ClaimTable";
import { DecisionCategoryCharts } from "./DecisionCategoryCharts";
import { HarnessRunView } from "./HarnessRunView";
import { LoadingOverlay } from "./LoadingOverlay";
import { useConfirmDialog } from "./useConfirmDialog";

type Filter = ClaimStatus | "all";

function validConcurrency(value: number): boolean {
  return value >= 1 && value <= 25;
}

function hasClaimStatus(
  claims: ClaimSummary[],
  statuses: ClaimStatus[],
): boolean {
  return claims.some((claim) => statuses.includes(claim.status));
}

const ACTIVE_RUN_STATUSES = ["planned", "running", "paused"];

function keepRunPolling(run: { status: string }): boolean {
  return ACTIVE_RUN_STATUSES.includes(run.status);
}

function DispatchControls({
  claims,
  reload,
}: Readonly<{
  claims: ClaimSummary[];
  reload: () => void;
}>) {
  const [concurrency, setConcurrency] = useState(3);
  const { ask, dialog } = useConfirmDialog();
  const [dispatchError, setDispatchError] = useState<string | null>(null);
  const [dispatching, setDispatching] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [resetting, setResetting] = useState(false);
  const { data: currentRun, reload: reloadCurrentRun } = useFetch(
    api.getCurrentRun,
    keepRunPolling,
  );
  const concurrencyIsValid = validConcurrency(concurrency);
  const controlsBusy = [dispatching, retrying, resetting].some(Boolean);
  const runIsActive =
    currentRun !== null && ACTIVE_RUN_STATUSES.includes(currentRun.status);
  const hasFailedClaims = hasClaimStatus(claims, ["error"]);
  const hasResettableClaims = hasClaimStatus(claims, [
    "in_progress",
    "waiting_for_sign_off",
    "sent_back",
    "decided",
    "error",
  ]);

  async function startDispatch() {
    setDispatchError(null);
    setDispatching(true);
    try {
      await api.startDispatch(concurrency);
      reloadCurrentRun();
    } catch (dispatchFailure) {
      const message =
        dispatchFailure instanceof Error
          ? dispatchFailure.message
          : "Could not start the dispatch";
      setDispatchError(
        message.includes("already active")
          ? "A queue run is already active. Resume or cancel it in Current agent run."
          : message,
      );
    } finally {
      setDispatching(false);
    }
  }

  async function retryFailed() {
    setDispatchError(null);
    setRetrying(true);
    try {
      await api.retryFailed(concurrency);
      reload();
    } catch (retryFailure) {
      setDispatchError(
        retryFailure instanceof Error
          ? retryFailure.message
          : "Could not retry failed claims",
      );
    } finally {
      setRetrying(false);
    }
  }

  async function resetClaims() {
    setDispatchError(null);
    setResetting(true);
    try {
      await api.resetClaims();
      reload();
    } catch (resetFailure) {
      setDispatchError(
        resetFailure instanceof Error
          ? resetFailure.message
          : "Could not reset claims",
      );
    } finally {
      setResetting(false);
    }
  }

  return (
    <>
      {resetting && <LoadingOverlay message="Resetting claims..." />}
      <div className="panel dispatch-controls" aria-label="Dispatch controls">
        <div>
          <h2>Concurrent claims</h2>
          <p className="dispatch-description">
            Choose how many claims the agent can process at the same time.
          </p>
        </div>
        <div className="dispatch-actions">
          <label className="dispatch-field">
            <span>Batch size</span>
            <input
              type="number"
              min={1}
              max={25}
              value={concurrency}
              onChange={(event) => {
                setConcurrency(Number(event.target.value));
              }}
            />
          </label>
          <button
            className="primary"
            type="button"
            disabled={dispatching || runIsActive || !concurrencyIsValid}
            onClick={() => {
              ask(
                {
                  title: "Start a dispatch?",
                  message: `The agent will work through waiting and sent-back claims, ${String(concurrency)} at a time.`,
                  confirmLabel: "Start dispatch",
                },
                () => {
                  void startDispatch();
                },
              );
            }}
          >
            {dispatching ? "Starting..." : "Start dispatch"}
          </button>
          <button
            className="secondary"
            type="button"
            disabled={!concurrencyIsValid || controlsBusy || !hasFailedClaims}
            onClick={() => {
              ask(
                {
                  title: "Retry failed claims?",
                  message: `The agent runs every failed claim again, ${String(concurrency)} at a time.`,
                  confirmLabel: "Retry claims",
                },
                () => {
                  void retryFailed();
                },
              );
            }}
          >
            {retrying ? "Retrying..." : "Retry failed claims"}
          </button>
          <button
            className="secondary"
            type="button"
            disabled={controlsBusy || !hasResettableClaims}
            onClick={() => {
              ask(
                {
                  title: "Reset active and completed claims?",
                  message:
                    "These claims go back to waiting and their decisions and events are cleared.",
                  confirmLabel: "Reset claims",
                },
                () => {
                  void resetClaims();
                },
              );
            }}
          >
            {resetting ? "Resetting..." : "Reset active and completed"}
          </button>
        </div>
        {dispatchError ? <p role="alert">{dispatchError}</p> : null}
      </div>
      {dialog}
    </>
  );
}

export function QueueView() {
  const { data: claims, error, reload } = useFetch(api.listClaims);
  const { data: identities, error: identityError } = useFetch(
    api.listClaimCustomerIdentities,
  );
  const [filter, setFilter] = useState<Filter>("all");

  if (error) {
    return <p role="alert">Could not load the claims: {error}</p>;
  }
  if (!claims) {
    return <p>Loading claims</p>;
  }

  const count = (status: ClaimStatus) =>
    claims.filter((claim) => claim.status === status).length;
  const shown =
    filter === "all"
      ? claims
      : claims.filter((claim) => claim.status === filter);

  return (
    <section className="page-with-loading">
      <DispatchControls claims={claims} reload={reload} />
      <HarnessRunView />
      <div className="filters" role="group" aria-label="Filter by status">
        <button
          aria-pressed={filter === "all"}
          onClick={() => {
            setFilter("all");
          }}
          type="button"
        >
          All ({claims.length})
        </button>
        {STATUS_ORDER.map((status) => (
          <button
            key={status}
            aria-pressed={filter === status}
            onClick={() => {
              setFilter(status);
            }}
            type="button"
          >
            {statusLabel(status)} ({count(status)})
          </button>
        ))}
      </div>
      <DecisionCategoryCharts claims={claims} />
      <div className="panel">
        {identityError && (
          <p role="alert">Could not load customer details: {identityError}</p>
        )}
        <div
          className="claim-table-scroll"
          role="region"
          aria-label="Claims table"
        >
          <ClaimTable
            claims={shown}
            identities={identities}
            identityError={identityError}
          />
        </div>
      </div>
    </section>
  );
}
