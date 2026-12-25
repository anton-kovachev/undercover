"use client";

import type {
  ConfigurationVersion,
  ImprovementRound,
  RecipeVersion,
} from "../lib/types";
import { StatusLabel } from "./StatusLabel";

function stoppedWithReason(round: ImprovementRound): boolean {
  return round.status === "stopped" && Boolean(round.error_reason);
}

function showDetails(
  configDiff: string | null | undefined,
  recipeDiff: string | null | undefined,
  failed: boolean,
  stopped: boolean,
): boolean {
  return Boolean(configDiff) || Boolean(recipeDiff) || failed || stopped;
}

export function RoundHistory({
  rounds,
  configurations,
  recipes,
}: Readonly<{
  rounds: ImprovementRound[];
  configurations: ConfigurationVersion[];
  recipes: RecipeVersion[];
}>) {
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
            {rounds.map((round) => {
              const configDiff = configurations.find(
                (version) => version.version === round.tried_version,
              )?.diff;
              const recipeDiff = recipes.find(
                (version) => version.version === round.recipe_version,
              )?.diff;
              const failed = round.status === "error";
              const stopped = stoppedWithReason(round);
              return (
                <tr key={round.round_id}>
                  <td className="mono">
                    {showDetails(configDiff, recipeDiff, failed, stopped) ? (
                      <details>
                        <summary>{round.round_id}</summary>
                        {stopped && <p>{round.error_reason}</p>}
                        {failed && (
                          <dl className="round-failure" role="alert">
                            <dt>What went wrong</dt>
                            <dd>
                              {round.error_reason ??
                                "No failure details were recorded."}
                            </dd>
                            <dt>Last step reached</dt>
                            <dd>{round.progress ?? "Not recorded"}</dd>
                            <dt>Started</dt>
                            <dd>
                              {new Date(round.created_at).toLocaleString()}
                            </dd>
                            <dt>Failed</dt>
                            <dd>
                              {new Date(round.updated_at).toLocaleString()}
                            </dd>
                            <dt>Cost before failing</dt>
                            <dd>${round.cost.toFixed(4)}</dd>
                            <dt>Next step</dt>
                            <dd>
                              Check the round's proposals and versions, then
                              start a new round once the cause is resolved.
                            </dd>
                          </dl>
                        )}
                        {configDiff && (
                          <>
                            <p>Version diff</p>
                            <pre className="diff">{configDiff}</pre>
                          </>
                        )}
                        {recipeDiff && (
                          <>
                            <p>Recipe diff</p>
                            <pre className="diff">{recipeDiff}</pre>
                          </>
                        )}
                      </details>
                    ) : (
                      round.round_id
                    )}
                  </td>
                  <td>
                    <StatusLabel status={round.status} />
                  </td>
                  <td>{round.tried_version ?? "-"}</td>
                  <td>{round.verdict ?? "-"}</td>
                  <td className="number mono">${round.cost.toFixed(4)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
