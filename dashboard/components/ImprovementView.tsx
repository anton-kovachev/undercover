"use client";

import { useCallback, useState } from "react";
import { api } from "../lib/api";
import { useHandlerAccess, type HandlerAccess } from "../lib/handlerAccess";
import type { ImprovementProposal, ImprovementRound } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { ImprovementCharts } from "./ImprovementCharts";
import { LoadingOverlay } from "./LoadingOverlay";
import { StatusLabel } from "./StatusLabel";
import { useConfirmDialog, type ConfirmControls } from "./useConfirmDialog";

type Action = (work: () => Promise<unknown>, success: string) => void;

export function ImprovementView() {
  const roundsFetch = useFetch(api.listImprovementRounds);
  const currentFetch = useFetch(api.getCurrentImprovementRound);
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
          busy={busy}
          decisionReason={decisionReason}
          setDecisionReason={setDecisionReason}
          action={action}
        />
      )}
      <ImprovementCharts current={current} rounds={roundsFetch.data} />
      <RoundHistory rounds={roundsFetch.data} />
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

function CurrentRound({
  access,
  confirm,
  round,
  proposal,
  busy,
  decisionReason,
  setDecisionReason,
  action,
}: Readonly<{
  access: HandlerAccess;
  confirm: ConfirmControls["ask"];
  round: ImprovementRound;
  proposal: ImprovementProposal | undefined;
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
      {proposal && (
        <ProposalReview
          access={access}
          confirm={confirm}
          proposal={proposal}
          busy={busy}
          decisionReason={decisionReason}
          setDecisionReason={setDecisionReason}
          action={action}
        />
      )}
    </div>
  );
}

function ProposalReview({
  access,
  confirm,
  proposal,
  busy,
  decisionReason,
  setDecisionReason,
  action,
}: Readonly<{
  access: HandlerAccess;
  confirm: ConfirmControls["ask"];
  proposal: ImprovementProposal;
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

function RoundHistory({ rounds }: Readonly<{ rounds: ImprovementRound[] }>) {
  return (
    <div className="panel">
      <h2>Round history</h2>
      {rounds.length === 0 ? (
        <p>No improvement rounds yet. Start one above to see it here.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Round</th>
              <th>Status</th>
              <th>Version</th>
              <th>Verdict</th>
              <th className="number">Cost</th>
            </tr>
          </thead>
          <tbody>
            {rounds.map((round) => (
              <tr key={round.round_id}>
                <td className="mono">{round.round_id}</td>
                <td>
                  <StatusLabel status={round.status} />
                </td>
                <td>{round.tried_version ?? "-"}</td>
                <td>{round.verdict ?? "-"}</td>
                <td className="number mono">${round.cost.toFixed(4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
