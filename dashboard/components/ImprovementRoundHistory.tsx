"use client";

import type {
  ConfigurationVersion,
  ImprovementRound,
  RecipeVersion,
} from "../lib/types";
import { StatusLabel } from "./StatusLabel";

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
              return (
                <tr key={round.round_id}>
                  <td className="mono">
                    {(configDiff ?? recipeDiff) ? (
                      <details>
                        <summary>{round.round_id}</summary>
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
