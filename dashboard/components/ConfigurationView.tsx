"use client";

import Link from "next/link";
import { api } from "../lib/api";
import { useFetch } from "../lib/useFetch";
import { StatusLabel } from "./StatusLabel";

export function ConfigurationView() {
  const { data: versions, error } = useFetch(api.listConfigurations);
  if (error) {
    return <p role="alert">Could not load configuration: {error}</p>;
  }
  if (!versions) {
    return <p>Loading configuration...</p>;
  }
  return (
    <section className="panel">
      {versions.length === 0 ? (
        <p>No configuration versions yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Version</th>
              <th>Model</th>
              <th>Reasoning</th>
              <th>Status</th>
              <th>Change</th>
              <th>Scores</th>
            </tr>
          </thead>
          <tbody>
            {versions.map((version) => (
              <tr key={version.version}>
                <td className="mono">v{version.version}</td>
                <td className="mono">{version.model}</td>
                <td>{version.reasoning_effort}</td>
                <td>
                  <StatusLabel
                    status={version.is_current ? "current" : "archived"}
                  />
                </td>
                <td>{version.change_summary}</td>
                <td>
                  {version.diff ? (
                    <details>
                      <summary>View diff</summary>
                      <pre className="diff">{version.diff}</pre>
                    </details>
                  ) : (
                    "Initial version"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p>
        <Link href="/improvement">Open improvement rounds</Link>
      </p>
    </section>
  );
}
