import Link from "next/link";
import { decisionLabel, formatClaimType, formatMoney } from "../lib/format";
import type { ClaimCustomerIdentity, ClaimSummary } from "../lib/types";
import { StatusBadge } from "./StatusBadge";

function CustomerCell({
  identity,
  loading,
}: Readonly<{
  identity: ClaimCustomerIdentity | undefined;
  loading: boolean;
}>) {
  if (!identity) {
    return <td>{loading ? "Loading customer" : "Customer unavailable"}</td>;
  }
  return (
    <td>
      <span>{identity.customer_name ?? "Name unavailable"}</span>
      <br />
      <span>{identity.customer_id}</span>
    </td>
  );
}

export function ClaimTable({
  claims,
  identities,
  identityError,
}: Readonly<{
  claims: ClaimSummary[];
  identities: ClaimCustomerIdentity[] | null;
  identityError: string | null;
}>) {
  if (claims.length === 0) {
    return <p>No claims with this status.</p>;
  }
  const identitiesByClaim = new Map(
    identities?.map((identity) => [identity.claim_id, identity]) ?? [],
  );
  return (
    <table>
      <thead>
        <tr>
          <th>Claim</th>
          <th>Customer</th>
          <th>Type</th>
          <th>Submitted</th>
          <th className="number">Claimed</th>
          <th>Status</th>
          <th>Decision</th>
          <th className="number">Payout</th>
        </tr>
      </thead>
      <tbody>
        {claims.map((claim) => (
          <tr key={claim.claim_id}>
            <td>
              <Link href={`/claims/${claim.claim_id}`}>{claim.claim_id}</Link>
            </td>
            <CustomerCell
              identity={identitiesByClaim.get(claim.claim_id)}
              loading={identities === null && identityError === null}
            />
            <td>{formatClaimType(claim.claim_type)}</td>
            <td>{claim.submitted_on}</td>
            <td className="number">{formatMoney(claim.amount_claimed)}</td>
            <td>
              <StatusBadge
                status={claim.status}
                errorReason={claim.error_reason}
              />
            </td>
            <td>
              {claim.decision ? decisionLabel(claim.decision) : "None yet"}
            </td>
            <td className="number">
              {claim.payout === null ? "None" : formatMoney(claim.payout)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
