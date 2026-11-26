"use client";

import { useState } from "react";
import { api } from "../lib/api";
import { useHandlerAccess } from "../lib/handlerAccess";
import { useConfirmDialog } from "./useConfirmDialog";
import type { HandlerAccess } from "../lib/handlerAccess";
import type { Claim, Handler } from "../lib/types";

function errorText(failure: unknown): string {
  return failure instanceof Error ? failure.message : "Request failed";
}

const SIGN_OFF_POLL_ATTEMPTS = 20;
const SIGN_OFF_POLL_INTERVAL_MS = 250;

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

/**
 * The sign-off endpoint returns right away and, for a durable claim, finishes
 * the payment on a background task. Poll until the claim leaves "in_progress"
 * instead of assuming the immediate response is final.
 */
async function pollUntilSignOffSettles(claimId: string): Promise<Claim> {
  let claim = await api.getClaim(claimId);
  let attempt = 0;
  while (claim.status === "in_progress" && attempt < SIGN_OFF_POLL_ATTEMPTS) {
    await wait(SIGN_OFF_POLL_INTERVAL_MS);
    claim = await api.getClaim(claimId);
    attempt += 1;
  }
  return claim;
}

export function RunAgentButton({
  claimId,
  onStarted,
  onBusyChange,
}: Readonly<{
  claimId: string;
  onStarted: () => void;
  onBusyChange: (busy: boolean) => void;
}>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = () => {
    setError(null);
    setBusy(true);
    onBusyChange(true);
    api
      .runAgent(claimId)
      .then(onStarted, (failure: unknown) => {
        setError(errorText(failure));
      })
      .finally(() => {
        setBusy(false);
        onBusyChange(false);
      });
  };

  return (
    <div>
      <button className="primary" disabled={busy} onClick={run} type="button">
        {busy ? "Starting..." : "Run agent"}
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function RetryAgentButton({
  claimId,
  onStarted,
  onBusyChange,
}: Readonly<{
  claimId: string;
  onStarted: () => void;
  onBusyChange: (busy: boolean) => void;
}>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const retry = () => {
    setError(null);
    setBusy(true);
    onBusyChange(true);
    api
      .retryAgent(claimId)
      .then(onStarted, (failure: unknown) => {
        setError(errorText(failure));
      })
      .finally(() => {
        setBusy(false);
        onBusyChange(false);
      });
  };

  return (
    <div>
      <button className="primary" disabled={busy} onClick={retry} type="button">
        {busy ? "Retrying..." : "Retry claim"}
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function ResetClaimButton({
  claimId,
  onReset,
  onBusyChange,
}: Readonly<{
  claimId: string;
  onReset: () => void;
  onBusyChange: (busy: boolean) => void;
}>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reset = () => {
    setError(null);
    setBusy(true);
    onBusyChange(true);
    api
      .resetClaim(claimId)
      .then(onReset, (failure: unknown) => {
        setError(errorText(failure));
      })
      .finally(() => {
        setBusy(false);
        onBusyChange(false);
      });
  };

  const { ask, dialog } = useConfirmDialog();

  return (
    <div>
      <button
        className="secondary"
        disabled={busy}
        onClick={() => {
          ask(
            {
              title: "Reset this claim?",
              message:
                "The claim goes back to waiting and its decision and events are cleared.",
              confirmLabel: "Reset claim",
            },
            reset,
          );
        }}
        type="button"
      >
        {busy ? "Resetting..." : "Reset claim"}
      </button>
      {error && <p role="alert">{error}</p>}
      {dialog}
    </div>
  );
}

function chosenHandlerId(
  access: HandlerAccess,
  picked: string,
  allowed: Handler[],
): string {
  if (!access.configured) {
    return picked || allowed[0]?.handler_id || "";
  }
  return access.canApprove ? (access.handler?.handler_id ?? "") : "";
}

export function SignOffPanel({
  claim,
  handlers,
  onDone,
  onBusyChange,
}: Readonly<{
  claim: Claim;
  handlers: Handler[];
  onDone: () => void;
  onBusyChange: (busy: boolean) => void;
}>) {
  const access = useHandlerAccess(handlers);
  const allowed = handlers.filter((handler) => handler.can_approve_over_limit);
  const [handlerId, setHandlerId] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = chosenHandlerId(access, handlerId, allowed);

  const signOffAndPay = () => {
    setError(null);
    setBusy(true);
    onBusyChange(true);
    api
      .signOff(claim.claim_id, chosen)
      .then((signedOff) =>
        signedOff.status === "in_progress"
          ? pollUntilSignOffSettles(claim.claim_id)
          : signedOff,
      )
      .then((settled) =>
        settled.status === "decided" && settled.paid_amount == null
          ? api.pay(claim.claim_id, settled.payout ?? 0)
          : undefined,
      )
      .then(onDone, (failure: unknown) => {
        setError(errorText(failure));
      })
      .finally(() => {
        setBusy(false);
        onBusyChange(false);
      });
  };

  const reject = () => {
    setError(null);
    setBusy(true);
    onBusyChange(true);
    api
      .rejectSignOff(claim.claim_id, chosen, note)
      .then(onDone, (failure: unknown) => {
        setError(errorText(failure));
      })
      .finally(() => {
        setBusy(false);
        onBusyChange(false);
      });
  };

  return (
    <div className="signoff">
      <SignOffHandler
        access={access}
        allowed={allowed}
        chosen={chosen}
        busy={busy}
        onChoose={setHandlerId}
      />
      <div className="signoff-field signoff-note">
        <label htmlFor="signoff-note">Rejection note</label>
        <textarea
          id="signoff-note"
          value={note}
          disabled={busy}
          onChange={(event) => {
            setNote(event.target.value);
          }}
          placeholder="Explain what needs reviewing"
        />
      </div>
      <div className="signoff-actions">
        <button
          className="primary"
          onClick={signOffAndPay}
          type="button"
          disabled={busy || !chosen}
        >
          {busy ? "Saving..." : "Approve and pay"}
        </button>
        <button
          className="danger"
          onClick={reject}
          type="button"
          disabled={busy || !chosen || !note.trim()}
        >
          Reject and review
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

function SignOffHandler({
  access,
  allowed,
  chosen,
  busy,
  onChoose,
}: Readonly<{
  access: HandlerAccess;
  allowed: Handler[];
  chosen: string;
  busy: boolean;
  onChoose: (handlerId: string) => void;
}>) {
  if (!access.configured) {
    return (
      <div className="signoff-field">
        <label htmlFor="signoff-handler">Handler</label>
        <select
          id="signoff-handler"
          value={chosen}
          disabled={busy}
          onChange={(event) => {
            onChoose(event.target.value);
          }}
        >
          {allowed.map((handler) => (
            <option key={handler.handler_id} value={handler.handler_id}>
              {handler.name}
            </option>
          ))}
        </select>
      </div>
    );
  }
  return (
    <div className="signoff-field">
      {access.canApprove && access.handler ? (
        <p>Signing off as {access.handler.name}</p>
      ) : (
        <p role="alert">
          You cannot approve or reject this payout, because it is over the
          approval limit. {access.reason}
        </p>
      )}
    </div>
  );
}
