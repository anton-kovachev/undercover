"use client";

import type { ImprovementRound } from "../lib/types";

type MetricKey =
  "accuracy" | "average_grade" | "cost_per_claim" | "time_per_claim";

interface MetricDefinition {
  key: MetricKey;
  label: string;
  direction: "higher" | "lower";
}

const METRICS: MetricDefinition[] = [
  { key: "accuracy", label: "Accuracy", direction: "higher" },
  { key: "average_grade", label: "Average grade", direction: "higher" },
  { key: "cost_per_claim", label: "Cost per claim", direction: "lower" },
  { key: "time_per_claim", label: "Time per claim", direction: "lower" },
];

function score(scores: Record<string, number>, key: MetricKey): number | null {
  const aliases: Record<MetricKey, string[]> = {
    accuracy: ["accuracy", "decision_accuracy"],
    average_grade: ["average_grade", "grade"],
    cost_per_claim: ["cost_per_claim", "model_cost_per_claim"],
    time_per_claim: ["time_per_claim", "seconds_per_claim"],
  };
  for (const alias of aliases[key]) {
    if (Object.hasOwn(scores, alias)) {
      return scores[alias];
    }
  }
  return null;
}

function formatValue(value: number | null, key: MetricKey): string {
  if (value === null) {
    return "-";
  }
  if (key === "accuracy") {
    return `${(value * 100).toFixed(1)}%`;
  }
  if (key === "cost_per_claim") {
    return `$${value.toFixed(4)}`;
  }
  return value.toFixed(2);
}

function verdictLabel(verdict: string | null): string {
  if (verdict === null) {
    return "Pending";
  }
  const lower = verdict.toLowerCase();
  if (lower.includes("roll")) {
    return "Rolled back";
  }
  return lower.includes("kept") || lower.includes("keep") ? "Kept" : verdict;
}

function deltaClass(favorable: boolean | null): string {
  if (favorable === null) {
    return "number";
  }
  return favorable ? "number improved" : "number degraded";
}

function delta(
  before: number | null,
  after: number | null,
  direction: MetricDefinition["direction"],
): { label: string; favorable: boolean | null } {
  if (before === null || after === null) {
    return { label: "-", favorable: null };
  }
  const change = after - before;
  const favorableChange = direction === "higher" ? change : -change;
  const sign = favorableChange >= 0 ? "+" : "";
  let favorable: boolean | null = null;
  if (favorableChange > 0) {
    favorable = true;
  } else if (favorableChange < 0) {
    favorable = false;
  }
  return {
    label: `${sign}${favorableChange.toFixed(4)}`,
    favorable,
  };
}

export function ImprovementCharts({
  current,
  rounds,
}: Readonly<{
  current: ImprovementRound | null;
  rounds: ImprovementRound[];
}>) {
  return (
    <>
      <WithinRoundDiagram round={current} />
      <BetweenRoundsDiagram rounds={rounds} />
    </>
  );
}

function WithinRoundDiagram({
  round,
}: Readonly<{ round: ImprovementRound | null }>) {
  const hasComparison =
    round !== null &&
    Object.keys(round.before_scores).length > 0 &&
    Object.keys(round.after_scores).length > 0;
  return (
    <div className="panel improvement-diagram">
      <h2>Within-round comparison</h2>
      <p className="dispatch-description">
        Candidate scores are compared with the held-out baseline. Accuracy and
        grade should rise; cost and time should fall.
      </p>
      <svg
        className="round-flow"
        viewBox="0 0 720 110"
        role="img"
        aria-label="Within-round baseline, candidate, comparison and verdict flow"
      >
        <rect x="10" y="25" width="145" height="55" rx="10" />
        <text x="82" y="48" textAnchor="middle">
          Baseline
        </text>
        <text x="82" y="67" textAnchor="middle">
          held-out average
        </text>
        <path d="M155 52 H275" />
        <polygon points="275,52 263,45 263,59" />
        <rect x="280" y="25" width="145" height="55" rx="10" />
        <text x="352" y="48" textAnchor="middle">
          Candidate
        </text>
        <text x="352" y="67" textAnchor="middle">
          held-out average
        </text>
        <path d="M425 52 H545" />
        <polygon points="545,52 533,45 533,59" />
        <rect x="550" y="25" width="160" height="55" rx="10" />
        <text x="630" y="48" textAnchor="middle">
          Keep or rollback
        </text>
        <text x="630" y="67" textAnchor="middle">
          noise + tolerance
        </text>
      </svg>
      {!hasComparison ? (
        <p className="empty-diagram">
          Comparison values will appear after the round completes its evaluation
          runs.
        </p>
      ) : (
        <MetricTable before={round.before_scores} after={round.after_scores} />
      )}
    </div>
  );
}

function MetricTable({
  before,
  after,
}: Readonly<{
  before: Record<string, number>;
  after: Record<string, number>;
}>) {
  return (
    <table className="comparison-table">
      <thead>
        <tr>
          <th>Measure</th>
          <th className="number">Baseline</th>
          <th className="number">Candidate</th>
          <th className="number">Favorable delta</th>
        </tr>
      </thead>
      <tbody>
        {METRICS.map((metric) => {
          const beforeValue = score(before, metric.key);
          const afterValue = score(after, metric.key);
          const change = delta(beforeValue, afterValue, metric.direction);
          return (
            <tr key={metric.key}>
              <td>{metric.label}</td>
              <td className="number">{formatValue(beforeValue, metric.key)}</td>
              <td className="number">{formatValue(afterValue, metric.key)}</td>
              <td className={deltaClass(change.favorable)}>{change.label}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function BetweenRoundsDiagram({
  rounds,
}: Readonly<{ rounds: ImprovementRound[] }>) {
  const plotted = rounds
    .filter((round) => round.tried_version !== null)
    .slice()
    .reverse();
  return (
    <div className="panel improvement-diagram">
      <h2>Between-round version history</h2>
      <p className="dispatch-description">
        Held-out accuracy and grade are tracked for each version that was
        actually tried. A rollback remains visible but does not become the next
        baseline.
      </p>
      {plotted.length === 0 ? (
        <p className="empty-diagram">
          Version history will appear after an improvement round evaluates a
          candidate.
        </p>
      ) : (
        <>
          <VersionChart rounds={plotted} />
          <table className="comparison-table chart-data-table">
            <thead>
              <tr>
                <th>Version</th>
                <th className="number">Accuracy</th>
                <th className="number">Average grade</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {plotted.map((round) => (
                <tr key={round.round_id}>
                  <td>V{round.tried_version}</td>
                  <td className="number">
                    {formatValue(
                      score(round.after_scores, "accuracy"),
                      "accuracy",
                    )}
                  </td>
                  <td className="number">
                    {formatValue(
                      score(round.after_scores, "average_grade"),
                      "average_grade",
                    )}
                  </td>
                  <td>{verdictLabel(round.verdict)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}

function VersionChart({ rounds }: Readonly<{ rounds: ImprovementRound[] }>) {
  const width = 720;
  const height = 260;
  const left = 55;
  const right = 25;
  const top = 25;
  const bottom = 55;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const points = rounds.map((round, index) => {
    const accuracy = score(round.after_scores, "accuracy") ?? 0;
    const grade = (score(round.after_scores, "average_grade") ?? 0) / 3;
    const x = left + (plotWidth * index) / Math.max(rounds.length - 1, 1);
    return {
      round,
      x,
      accuracyY: top + plotHeight * (1 - accuracy),
      gradeY: top + plotHeight * (1 - grade),
    };
  });
  const accuracyLine = points
    .map((point) => `${String(point.x)},${String(point.accuracyY)}`)
    .join(" ");
  const gradeLine = points
    .map((point) => `${String(point.x)},${String(point.gradeY)}`)
    .join(" ");
  return (
    <div className="version-chart">
      <svg
        viewBox={`0 0 ${String(width)} ${String(height)}`}
        role="img"
        aria-label="Held-out accuracy and average grade by tried version"
      >
        <line x1={left} y1={top} x2={left} y2={height - bottom} />
        <line
          x1={left}
          y1={height - bottom}
          x2={width - right}
          y2={height - bottom}
        />
        <text x="12" y={top + 5}>
          100%
        </text>
        <text x="25" y={height - bottom + 5}>
          0%
        </text>
        <polyline className="accuracy-line" points={accuracyLine} />
        <polyline className="grade-line" points={gradeLine} />
        {points.map((point) => (
          <g key={point.round.round_id}>
            <circle
              className="accuracy-point"
              cx={point.x}
              cy={point.accuracyY}
              r="5"
            />
            <circle
              className="grade-point"
              cx={point.x}
              cy={point.gradeY}
              r="5"
            />
            <text x={point.x} y={height - 28} textAnchor="middle">
              {`V${String(point.round.tried_version)}`}
            </text>
            <text
              x={point.x}
              y={height - 12}
              textAnchor="middle"
              className="chart-verdict"
            >
              {verdictLabel(point.round.verdict)}
            </text>
          </g>
        ))}
      </svg>
      <div className="chart-legend">
        <span>
          <i className="legend-swatch accuracy-swatch" />
          Accuracy
        </span>
        <span>
          <i className="legend-swatch grade-swatch" />
          Grade / 3
        </span>
      </div>
    </div>
  );
}
