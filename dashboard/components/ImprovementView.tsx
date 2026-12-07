"use client";

import { useCallback, useState } from "react";
import { api } from "../lib/api";
import { useHandlerAccess, type HandlerAccess } from "../lib/handlerAccess";
import type {
  ConfigurationVersion,
  ImprovementProposal,
  ImprovementRound,
} from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { ImprovementCharts } from "./ImprovementCharts";
import { RoundHistory } from "./ImprovementRoundHistory";
import { LoadingOverlay } from "./LoadingOverlay";
import { StatusLabel } from "./StatusLabel";
import { useConfirmDialog, type ConfirmControls } from "./useConfirmDialog";

type Action = (work: () => Promise<unknown>, success: string) => void;

const keepRoundPolling = (round: ImprovementRound | null) =>
  round !== null && ["running", "evaluating"].includes(round.status);

const keepRoundsPolling = (rounds: ImprovementRound[]) =>
  rounds.some((round) => keepRoundPolling(round));

export function ImprovementView() {
  const roundsFetch = useFetch(api.listImprovementRounds, keepRoundsPolling);
  const currentFetch = useFetch(
    api.getCurrentImprovementRound,
    keepRoundPolling,
  );
  const current = currentFetch.data;
  const proposalLoader = useCallback(
    () =>
      current
        ? api.getImprovementProposals(current.round_id)
        : Promise.resolve([] as ImprovementProposal[]),
    [current],
  );
  const proposalsFetch = useFetch(proposalLoader);
  const [reason, setReason] = useState(
    "Improve the claim agent using the latest evaluation evidence.",
  );
  const [decisionReason, setDecisionReason] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const handlersFetch = useFetch(api.listHandlers);
  const access = useHandlerAccess(handlersFetch.data ?? []);
  const configurationsFetch = useFetch(api.listConfigurations);
  const recipesFetch = useFetch(api.listRecipes);
  const { ask, dialog } = useConfirmDialog();

  const action: Action = (work, success) => {
    setBusy(true);
    setMessage(null);
    void work()
      .then(() => {
        roundsFetch.reload();
        currentFetch.reload();
        proposalsFetch.reload();
        setMessage(success);
      })
      .catch((error: unknown) => {
        setMessage(
          error instanceof Error ? error.message : "The action failed.",
        );
      })
      .finally(() => {
        setBusy(false);
      });
  };

  const loadError =
    roundsFetch.error ??
    currentFetch.error ??
    proposalsFetch.error ??
    handlersFetch.error;
  if (loadError) {
    return (
      <p role="alert">
        Could not load improvement rounds: {loadError}. Reload the page to try
        again.
      </p>
    );
  }
  if (!roundsFetch.data || !handlersFetch.data) {
    return <p>Loading improvement rounds...</p>;
  }

  const pendingProposal = (proposalsFetch.data ?? []).find(
    (proposal) => proposal.status === "pending",
  );

  return (
    <section className="page-with-loading">
      {busy && <LoadingOverlay message="Updating improvement round..." />}
      {!access.canApprove && (
        <p className="panel" role="alert">
          You can follow improvement rounds but not start or stop one, or
          approve or reject a proposal. Only handlers who can sign off payouts
          over the limit may do that. {access.reason}
        </p>
      )}
      <RoundControls
        access={access}
        confirm={ask}
        current={current}
        reason={reason}
        busy={busy}
        message={message}
        setReason={setReason}
        action={action}
      />
      {current && (
        <CurrentRound
          access={access}
          confirm={ask}
          round={current}
          proposal={pendingProposal}
          configurations={configurationsFetch.data ?? []}
          busy={busy}
          decisionReason={decisionReason}
          setDecisionReason={setDecisionReason}
          action={action}
        />
      )}
      <ImprovementCharts current={current} rounds={roundsFetch.data} />
      <RoundHistory
        rounds={roundsFetch.data}
        configurations={configurationsFetch.data ?? []}
        recipes={recipesFetch.data ?? []}
      />
      {dialog}
    </section>
  );
}

function RoundControls({
  access,
  confirm,
  current,
  reason,
  busy,
  message,
  setReason,
  action,
}: Readonly<{
  access: HandlerAccess;
  confirm: ConfirmControls["ask"];
  current: ImprovementRound | null;
  reason: string;
  busy: boolean;
  message: string | null;
  setReason: (value: string) => void;
  action: Action;
}>) {
  return (
    <div className="panel improvement-controls">
      <h2>Run a round</h2>
      <p className="dispatch-description">
        The improver works from a snapshot of the current settings and waits for
        approval before changing the agent.
      </p>
      <label className="dispatch-field">
        <span>Reason</span>
        <textarea
          value={reason}
          onChange={(event) => {
            setReason(event.target.value);
          }}
          disabled={Boolean(current) || busy}
          required
        />
      </label>
      <div className="dispatch-actions">
        <button
          className="primary"
          type="button"
          disabled={
            !access.canApprove ||
            Boolean(current) ||
            busy ||
            reason.trim().length === 0
          }
          onClick={() => {
            confirm(
              {
                title: "Start an improvement round?",
                message:
                  "The improver will evaluate the current version and propose a change. Nothing changes until a handler approves it.",
                confirmLabel: "Start round",
              },
              () => {
                action(
                  () => api.startImprovementRound(reason),
                  "Improvement round started.",
                );
              },
            );
          }}
        >
          Start round
        </button>
        {current && (
          <button
            className="secondary"
            type="button"
            disabled={busy || !access.canApprove}
            onClick={() => {
              confirm(
                {
                  title: "Stop this improvement round?",
                  message:
                    "The current version stays as it is unless the round already reached its verdict.",
                  confirmLabel: "Stop round",
                },
                () => {
                  action(
                    () => api.stopImprovementRound(current.round_id),
                    "Improvement round stopped.",
                  );
                },
              );
            }}
          >
            Stop round
          </button>
        )}
      </div>
      {message && <p role="status">{message}</p>}
    </div>
  );
}

const PROGRESS_STEPS: { status: ImprovementRound["status"]; label: string }[] =
  [
    { status: "running", label: "Initial evaluations and improver work" },
    { status: "waiting_for_change_approval", label: "Change approval" },
    { status: "evaluating", label: "Final evaluations" },
    { status: "waiting_for_recipe_approval", label: "Recipe approval" },
    { status: "finished", label: "Verdict" },
  ];

function RoundProgress({ round }: Readonly<{ round: ImprovementRound }>) {
  if (round.status === "stopped" || round.status === "error") {
    return (
      <div className="round-progress">
        <p className="round-progress-note">
          {round.status === "error"
            ? `The improver failed: ${round.error_reason ?? "No failure details were recorded."}`
            : "Stopped before completion."}
        </p>
      </div>
    );
  }
  const stepIndex = PROGRESS_STEPS.findIndex(
    (step) => step.status === round.status,
  );
  return (
    <div className="round-progress">
      <ol className="round-progress-steps">
        {PROGRESS_STEPS.map((step, index) => {
          let state: "done" | "current" | "pending" = "pending";
          if (index < stepIndex) {
            state = "done";
          } else if (index === stepIndex) {
            state = "current";
          }
          return (
            <li key={step.status} className={`round-progress-step ${state}`}>
              {step.label}
            </li>
          );
        })}
      </ol>
      {round.progress && (
        <p className="round-progress-note">{round.progress}</p>
      )}
    </div>
  );
}

function CurrentRound({
  access,
  confirm,
  round,
  proposal,
  configurations,
  busy,
  decisionReason,
  setDecisionReason,
  action,
}: Readonly<{
  access: HandlerAccess;
  confirm: ConfirmControls["ask"];
  round: ImprovementRound;
  proposal: ImprovementProposal | undefined;
  configurations: ConfigurationVersion[];
  busy: boolean;
  decisionReason: string;
  setDecisionReason: (value: string) => void;
  action: Action;
}>) {
  return (
    <div className="panel">
      <h2>Current round</h2>
      <dl className="round-summary">
        <div>
          <dt>Round</dt>
          <dd className="mono">{round.round_id}</dd>
        </div>
        <div>
          <dt>Status</dt>
          <dd>
            <StatusLabel status={round.status} />
          </dd>
        </div>
        <div>
          <dt>Current version</dt>
          <dd>{round.current_version}</dd>
        </div>
        <div>
          <dt>Recipe</dt>
          <dd>{round.recipe_version}</dd>
        </div>
        <div>
          <dt>Cost</dt>
          <dd className="mono">${round.cost.toFixed(4)}</dd>
        </div>
      </dl>
      <RoundProgress round={round} />
      {round.error_reason && (
        <p className="failure-details" role="alert">
          {round.error_reason}
        </p>
      )}
      {proposal && (
        <ProposalReview
          access={access}
          confirm={confirm}
          proposal={proposal}
          configurations={configurations}
          currentVersion={round.current_version}
          busy={busy}
          decisionReason={decisionReason}
          setDecisionReason={setDecisionReason}
          action={action}
        />
      )}
    </div>
  );
}

function ModelSettingsDiff({
  proposal,
  configurations,
  currentVersion,
}: Readonly<{
  proposal: ImprovementProposal;
  configurations: ConfigurationVersion[];
  currentVersion: number;
}>) {
  const before = configurations.find(
    (version) => version.version === currentVersion,
  );
  if (!before || proposal.kind !== "configuration") {
    return null;
  }
  const afterModel = proposal.model ?? before.model;
  const afterEffort = proposal.reasoning_effort ?? before.reasoning_effort;
  const modelChanged = afterModel !== before.model;
  const effortChanged = afterEffort !== before.reasoning_effort;
  if (!modelChanged && !effortChanged) {
    return null;
  }
  return (
    <table className="comparison-table model-settings-diff">
      <thead>
        <tr>
          <th>Setting</th>
          <th>Before</th>
          <th>After</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>Model</td>
          <td className={modelChanged ? "degraded" : undefined}>
            {before.model}
          </td>
          <td className={modelChanged ? "improved" : undefined}>
            {afterModel}
          </td>
        </tr>
        <tr>
          <td>Reasoning effort</td>
          <td className={effortChanged ? "degraded" : undefined}>
            {before.reasoning_effort}
          </td>
          <td className={effortChanged ? "improved" : undefined}>
            {afterEffort}
          </td>
        </tr>
      </tbody>
    </table>
  );
}

function ProposalReview({
  access,
  confirm,
  proposal,
  configurations,
  currentVersion,
  busy,
  decisionReason,
  setDecisionReason,
  action,
}: Readonly<{
  access: HandlerAccess;
  confirm: ConfirmControls["ask"];
  proposal: ImprovementProposal;
  configurations: ConfigurationVersion[];
  currentVersion: number;
  busy: boolean;
  decisionReason: string;
  setDecisionReason: (value: string) => void;
  action: Action;
}>) {
  return (
    <div className="proposal">
      <h3>Proposal awaiting approval</h3>
      <p>{proposal.change_summary}</p>
      <p>{proposal.proposer_reason}</p>
      <ModelSettingsDiff
        proposal={proposal}
        configurations={configurations}
        currentVersion={currentVersion}
      />
      {proposal.diff && <pre className="diff">{proposal.diff}</pre>}
      <label className="dispatch-field">
        <span>Decision note</span>
        <textarea
          value={decisionReason}
          onChange={(event) => {
            setDecisionReason(event.target.value);
          }}
          placeholder="Explain your decision"
        />
      </label>
      <div className="dispatch-actions">
        {[true, false].map((approved) => (
          <button
            className={approved ? "primary" : "secondary"}
            type="button"
            key={String(approved)}
            disabled={
              busy || !access.canApprove || decisionReason.trim().length === 0
            }
            onClick={() => {
              confirm(
                {
                  title: approved
                    ? "Approve this proposal?"
                    : "Reject this proposal?",
                  message: approved
                    ? "The proposed change will be evaluated and kept only if it meets the objectives."
                    : "The improver receives your note and may propose again.",
                  confirmLabel: approved
                    ? "Approve proposal"
                    : "Reject proposal",
                },
                () => {
                  action(
                    () =>
                      api.decideImprovementProposal(
                        proposal.proposal_id,
                        approved,
                        decisionReason,
                      ),
                    approved ? "Proposal approved." : "Proposal rejected.",
                  );
                },
              );
            }}
          >
            {approved ? "Approve proposal" : "Reject proposal"}
          </button>
        ))}
      </div>
    </div>
  );
}
