import Link from "next/link";
import { decisionLabel, formatClaimType, formatMoney } from "../lib/format";
import type { ClaimSummary } from "../lib/types";
import { StatusBadge } from "./StatusBadge";

export function ClaimTable({ claims }: Readonly<{ claims: ClaimSummary[] }>) {
  if (claims.length === 0) {
    return <p>No claims with this status.</p>;
  }
  return (
    <table>
      <thead>
        <tr>
          <th>Claim</th>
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
