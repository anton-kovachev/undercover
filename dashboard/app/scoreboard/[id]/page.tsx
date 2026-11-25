"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { api } from "../../../lib/api";
import { useFetch } from "../../../lib/useFetch";

export default function ScoreboardDetailPage() {
  const params = useParams<{ id: string }>();
  const { data: evaluation, error } = useFetch(() =>
    api.getEvaluation(params.id),
  );

  if (error) {
    return <p role="alert">Could not load evaluation: {error}</p>;
  }
  if (!evaluation) {
    return <p>Loading evaluation</p>;
  }

  const { metrics } = evaluation;
  return (
    <div>
      <Link href="/scoreboard">Back to Scoreboard</Link>
      <h1>{evaluation.evaluation_id}</h1>
      <p className="tagline">
        {evaluation.set_label} set, {evaluation.status}
      </p>
      <div className="metric-grid">
        <div className="panel">
          <strong>Decision accuracy</strong>
          <span>
            {metrics.decision_accuracy === null
              ? "-"
              : `${(metrics.decision_accuracy * 100).toFixed(1)}%`}
          </span>
        </div>
        <div className="panel">
          <strong>Accuracy</strong>
          <span>
            {metrics.accuracy === null
              ? "-"
              : `${(metrics.accuracy * 100).toFixed(1)}%`}
          </span>
        </div>
        <div className="panel">
          <strong>Mistake cost</strong>
          <span>${(metrics.mistake_cost ?? 0).toFixed(2)}</span>
        </div>
        <div className="panel">
          <strong>Straight-through rate</strong>
          <span>
            {metrics.straight_through_rate === null
              ? "-"
              : `${(metrics.straight_through_rate * 100).toFixed(1)}%`}
          </span>
        </div>
        <div className="panel">
          <strong>Model cost per claim</strong>
          <span>${(metrics.model_cost_per_claim ?? 0).toFixed(4)}</span>
        </div>
        <div className="panel">
          <strong>Time per claim</strong>
          <span>{(metrics.time_per_claim ?? 0).toFixed(2)}s</span>
        </div>
      </div>
      <div className="panel">
        <h2>Claim comparisons</h2>
        <table>
          <thead>
            <tr>
              <th>Copy</th>
              <th>Handler</th>
              <th>Agent</th>
              <th>Handler payout</th>
              <th>Agent payout</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {evaluation.claims.map((claim) => (
              <tr key={claim.copy_claim_id}>
                <td>
                  <Link href={`/claims/${claim.copy_claim_id}`}>
                    {claim.copy_claim_id}
                  </Link>
                </td>
                <td>{claim.handler_decision}</td>
                <td>{claim.agent_decision ?? "refer"}</td>
                <td>${claim.handler_payout.toFixed(2)}</td>
                <td>${(claim.agent_payout ?? 0).toFixed(2)}</td>
                <td>{claim.miss_classification ?? "match"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
