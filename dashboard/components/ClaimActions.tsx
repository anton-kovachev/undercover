"use client";

import { useState } from "react";
import { api } from "../lib/api";
import type { Claim, Handler } from "../lib/types";

function errorText(failure: unknown): string {
  return failure instanceof Error ? failure.message : "Request failed";
}

export function RunAgentButton({
  claimId,
  onStarted,
}: Readonly<{ claimId: string; onStarted: () => void }>) {
  const [error, setError] = useState<string | null>(null);

  const run = () => {
    setError(null);
    api.runAgent(claimId).then(onStarted, (failure: unknown) => {
      setError(errorText(failure));
    });
  };

  return (
    <div>
      <button className="primary" onClick={run} type="button">
        Run agent
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function SignOffPanel({
  claim,
  handlers,
  onDone,
}: Readonly<{ claim: Claim; handlers: Handler[]; onDone: () => void }>) {
  const allowed = handlers.filter((handler) => handler.can_approve_over_limit);
  const [handlerId, setHandlerId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const chosen = handlerId || allowed[0]?.handler_id || "";

  const signOffAndPay = () => {
    setError(null);
    api
      .signOff(claim.claim_id, chosen)
      .then(() => api.pay(claim.claim_id, claim.payout ?? 0))
      .then(onDone, (failure: unknown) => {
        setError(errorText(failure));
        onDone();
      });
  };

  return (
    <div className="signoff">
      <label>
        Handler
        <select
          value={chosen}
          onChange={(event) => {
            setHandlerId(event.target.value);
          }}
        >
          {allowed.map((handler) => (
            <option key={handler.handler_id} value={handler.handler_id}>
              {handler.name}
            </option>
          ))}
        </select>
      </label>
      <button className="primary" onClick={signOffAndPay} type="button">
        Sign off and pay
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
