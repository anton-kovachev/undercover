"use client";

import { useCallback, useState } from "react";
import { api } from "../lib/api";
import { decisionLabel, formatClaimType, formatMoney } from "../lib/format";
import type { Claim, ClaimSource, Handler } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import {
  ResetClaimButton,
  RetryAgentButton,
  RunAgentButton,
  SignOffPanel,
} from "./ClaimActions";
import { EventList } from "./EventList";
import { LoadingOverlay } from "./LoadingOverlay";
import { HistoryPanel, PolicyPanel } from "./PolicyPanels";
import { StatusBadge } from "./StatusBadge";

// The agent can still be working after it decides, for example to pay.
const isRunning = (claim: Claim) =>
  claim.status === "in_progress" ||
  claim.status === "sent_back" ||
  ["tool_call", "tool_result"].includes(claim.events.at(-1)?.kind ?? "");

function sourceLabel(source: ClaimSource): string {
  if (source.file) {
    return [
      source.file,
      source.system && `system: ${source.system}`,
      source.owner && `owner: ${source.owner}`,
      source.reviewed && `reviewed: ${source.reviewed}`,
    ]
      .filter(Boolean)
      .join(", ");
  }
  return source.source === "wording" ? "Policy wording" : "Claims manual";
}

function DecisionRecord({ claim }: Readonly<{ claim: Claim }>) {
  return (
    <>
      {claim.decided_by && (
        <>
          <dt>Decided by</dt>
          <dd>{claim.decided_by}</dd>
        </>
      )}
      {claim.manual_version && (
        <>
          <dt>Claims manual version</dt>
          <dd>{claim.manual_version}</dd>
        </>
      )}
      {claim.calculation && claim.calculation.length > 0 && (
        <>
          <dt>Calculation</dt>
          <dd>
            <ol>
              {claim.calculation.map((step) => (
                <li key={step.step}>
                  {step.step}: {formatMoney(step.amount)}
                </li>
              ))}
            </ol>
          </dd>
        </>
      )}
    </>
  );
}

function DecisionPanel({
  claim,
  handlers,
}: Readonly<{ claim: Claim; handlers: Handler[] }>) {
  const signedOffBy = handlers.find(
    (handler) => handler.handler_id === claim.signed_off_by,
  );
  if (claim.decision === null) {
    return <p>No decision yet.</p>;
  }
  return (
    <dl>
      <dt>Decision</dt>
      <dd>{decisionLabel(claim.decision)}</dd>
      <dt>Payout</dt>
      <dd>{formatMoney(claim.payout ?? 0)}</dd>
      <dt>Reason</dt>
      <dd>{claim.reason}</dd>
      <dt>Policy section</dt>
      <dd>{claim.policy_section}</dd>
      <DecisionRecord claim={claim} />
      <dt>Sign-off</dt>
      <dd>
        {claim.hold_source === "gateway" && claim.signed_off_by === null && (
          <p>
            Gateway refused the payment
            {claim.hold_reason ? `: ${claim.hold_reason}` : ""}. A handler must
            sign off.
          </p>
        )}
        {claim.signed_off_by === null ? (
          "Not signed off"
        ) : (
          <>
            <span>{signedOffBy?.name ?? claim.signed_off_by}</span> (
            {claim.sign_off_status ?? "approved"})
          </>
        )}
      </dd>
      {claim.sign_off_note && (
        <>
          <dt>Handler note</dt>
          <dd>{claim.sign_off_note}</dd>
        </>
      )}
      <dt>Payment</dt>
      <dd>
        {claim.paid_amount === null
          ? "Not paid"
          : `${formatMoney(claim.paid_amount)} paid`}
      </dd>
    </dl>
  );
}

function HandlerActions({
  claim,
  handlers,
  reload,
  onBusyChange,
}: Readonly<{
  claim: Claim;
  handlers: Handler[];
  reload: () => void;
  onBusyChange: (busy: boolean) => void;
}>) {
  if (claim.status === "waiting") {
    return (
      <RunAgentButton
        claimId={claim.claim_id}
        onBusyChange={onBusyChange}
        onStarted={reload}
      />
    );
  }
  if (claim.status === "error") {
    return (
      <>
        <RetryAgentButton
          claimId={claim.claim_id}
          onBusyChange={onBusyChange}
          onStarted={reload}
        />
        <ResetClaimButton
          claimId={claim.claim_id}
          onBusyChange={onBusyChange}
          onReset={reload}
        />
      </>
    );
  }
  if (claim.status === "decided") {
    return (
      <ResetClaimButton
        claimId={claim.claim_id}
        onBusyChange={onBusyChange}
        onReset={reload}
      />
    );
  }
  if (claim.status === "in_progress") {
    return (
      <ResetClaimButton
        claimId={claim.claim_id}
        onBusyChange={onBusyChange}
        onReset={reload}
      />
    );
  }
  if (claim.status === "sent_back") {
    return (
      <>
        <p>
          Sent back for review. If the agent does not resume now, the next
          dispatch will pick it up.
        </p>
        <ResetClaimButton
          claimId={claim.claim_id}
          onBusyChange={onBusyChange}
          onReset={reload}
        />
      </>
    );
  }
  if (!claim.evaluation_copy) {
    return (
      <>
        <SignOffPanel
          claim={claim}
          handlers={handlers}
          onBusyChange={onBusyChange}
          onDone={reload}
        />
        <ResetClaimButton
          claimId={claim.claim_id}
          onBusyChange={onBusyChange}
          onReset={reload}
        />
      </>
    );
  }
  return null;
}

function CustomerPanel({ claim }: Readonly<{ claim: Claim }>) {
  const claimId = claim.claim_id;
  const loadIdentity = useCallback(
    () => api.getClaimCustomerIdentity(claimId),
    [claimId],
  );
  const { data: identity, error: identityError } = useFetch(loadIdentity);
  let customerName = "Loading customer";
  if (identity?.claim_id === claimId) {
    customerName = identity.customer_name ?? "Name unavailable";
  } else if (identityError) {
    customerName = "Name unavailable";
  }
  return (
    <div className="panel">
      <h2>Customer</h2>
      <dl>
        <dt>Customer ID</dt>
        <dd>{claim.customer_id}</dd>
        <dt>Name</dt>
        <dd>{customerName}</dd>
      </dl>
      {identityError && (
        <p role="alert">Could not load customer details: {identityError}</p>
      )}
    </div>
  );
}

export function ClaimView({ claimId }: Readonly<{ claimId: string }>) {
  const [actionPending, setActionPending] = useState(false);
  const load = useCallback(() => api.getClaim(claimId), [claimId]);
  const { data: claim, error, reload } = useFetch(load, isRunning);
  const { data: handlers } = useFetch(api.listHandlers);

  if (error && !claim) {
    return <p role="alert">Could not load the claim: {error}</p>;
  }
  if (!claim) {
    return <p>Loading claim</p>;
  }

  return (
    <div className="page-with-loading">
      {actionPending && <LoadingOverlay message="Saving claim changes..." />}
      <div className="panel">
        <h1>
          {claim.claim_id}{" "}
          <StatusBadge status={claim.status} errorReason={claim.error_reason} />
        </h1>
        <p className="tagline">{claim.summary}</p>
        <p>
          {formatClaimType(claim.claim_type)}, incident on {claim.incident_date}{" "}
          in {claim.incident_location}. Claimed{" "}
          {formatMoney(claim.amount_claimed)}.
        </p>
        <HandlerActions
          claim={claim}
          handlers={handlers ?? []}
          reload={reload}
          onBusyChange={setActionPending}
        />
      </div>

      <div className="claim-layout">
        <div className="claim-main">
          <CustomerPanel claim={claim} />
          <div className="panel">
            <h2>Decision</h2>
            <DecisionPanel claim={claim} handlers={handlers ?? []} />
          </div>

          {(claim.decision_history?.length ?? 0) > 0 && (
            <div className="panel">
              <h2>Sent-back decisions</h2>
              {claim.decision_history?.map((review) => (
                <section key={review.review_id}>
                  <h3>
                    {decisionLabel(review.decision)} —{" "}
                    {formatMoney(review.payout ?? 0)}
                  </h3>
                  <p>{review.reason}</p>
                  <p>Policy section: {review.policy_section}</p>
                  <p>
                    Sent back by {review.handler_name} on {review.created_at}
                  </p>
                  <p>{review.note}</p>
                </section>
              ))}
            </div>
          )}

          {claim.sources && claim.sources.length > 0 && (
            <div className="panel">
              <h2>Context used</h2>
              <ul>
                {claim.sources.map((source) => (
                  <li key={source.source_id}>
                    {source.title}{" "}
                    <span className="tagline">({sourceLabel(source)})</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="panel">
            <h2>Story</h2>
            <p>{claim.story}</p>
            <h3>Items</h3>
            <ul>
              {claim.items.map((item) => (
                <li key={item.description}>
                  {item.description} ({item.category}):{" "}
                  {formatMoney(item.amount)}
                </li>
              ))}
            </ul>
            <h3>Documents</h3>
            {claim.documents.map((document) => (
              <details key={document.name}>
                <summary>
                  {document.name} ({document.type})
                </summary>
                <pre>{document.content}</pre>
              </details>
            ))}
          </div>

          <PolicyPanel policyId={claim.policy_id} />
          <HistoryPanel customerId={claim.customer_id} />
        </div>
        <aside className="claim-aside">
          {claim.status === "error" && claim.error_reason && (
            <details className="panel accordion failure-details" open>
              <summary>Failure details</summary>
              <p>{claim.error_reason}</p>
            </details>
          )}
          <details className="panel accordion" open>
            <summary>Agent activity</summary>
            <EventList events={claim.events} />
          </details>
        </aside>
      </div>
    </div>
  );
}
