"use client";

import { useCallback } from "react";
import { api } from "../lib/api";
import { formatClaimType, formatMoney } from "../lib/format";
import { useFetch } from "../lib/useFetch";

export function PolicyPanel({ policyId }: Readonly<{ policyId: string }>) {
  const load = useCallback(() => api.getPolicy(policyId), [policyId]);
  const { data: policy } = useFetch(load);
  if (!policy) {
    return null;
  }
  return (
    <div className="panel">
      <h2>Policy</h2>
      <p>
        {policy.policy_id}: {policy.plan.name} plan, {policy.status}. Trip to{" "}
        {policy.trip.destination}, {policy.trip.departs_on} to{" "}
        {policy.trip.returns_on}. Deductible{" "}
        {formatMoney(policy.plan.deductible)}.
      </p>
      {policy.add_ons.length > 0 && (
        <p>Add-ons: {policy.add_ons.map((addOn) => addOn.name).join(", ")}</p>
      )}
    </div>
  );
}

export function HistoryPanel({ customerId }: Readonly<{ customerId: string }>) {
  const load = useCallback(() => api.getClaimHistory(customerId), [customerId]);
  const { data: history } = useFetch(load);
  if (!history) {
    return null;
  }
  return (
    <div className="panel">
      <h2>Claim history</h2>
      {history.length === 0 ? (
        <p>No earlier claims.</p>
      ) : (
        <ul>
          {history.map((entry) => (
            <li key={entry.claim_id}>
              {entry.filed_on}: {formatClaimType(entry.claim_type)},{" "}
              {entry.outcome}, {formatMoney(entry.amount_paid)} paid
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
