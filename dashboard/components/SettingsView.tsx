"use client";

import { useState } from "react";
import { api } from "../lib/api";
import { useHandlerAccess } from "../lib/handlerAccess";
import type { PlatformSettings } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { ThemeSwitch } from "./ThemeSwitch";
import { useConfirmDialog } from "./useConfirmDialog";

const settingKeys: (keyof PlatformSettings)[] = [
  "approval_limit",
  "minimum_accuracy",
  "minimum_grade",
  "accuracy_noise",
  "grade_noise",
  "cost_noise",
  "time_noise",
  "accuracy_tolerance",
  "grade_tolerance",
  "cost_tolerance",
  "time_tolerance",
  "round_budget",
  "evaluation_concurrency",
];

export function SettingsView() {
  const { data, error, reload } = useFetch(api.getSettings);
  const handlersFetch = useFetch(api.listHandlers);
  const access = useHandlerAccess(handlersFetch.data ?? []);
  const { ask, dialog } = useConfirmDialog();
  const [edited, setEdited] = useState<PlatformSettings | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  if (error ?? handlersFetch.error) {
    return (
      <p role="alert">
        Could not load settings: {error ?? handlersFetch.error}. Reload the page
        to try again.
      </p>
    );
  }
  if (!data || !handlersFetch.data) {
    return <p>Loading settings...</p>;
  }
  const settings = edited ?? data.settings;

  async function save() {
    setSaving(true);
    setMessage(null);
    try {
      await api.updateSettings(settings);
      setMessage("Settings saved.");
      reload();
    } catch (failure) {
      setMessage(
        failure instanceof Error ? failure.message : "Could not save settings",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="settings-view">
      <div className="panel">
        <h2>Appearance</h2>
        <ThemeSwitch />
      </div>
      <div className="panel">
        <h2>Platform settings</h2>
        {access.canApprove ? null : (
          <p role="alert">
            You can view these settings but not change them. Only handlers who
            can sign off payouts over the limit may change settings.{" "}
            {access.reason}
          </p>
        )}
        <div className="settings-grid">
          {settingKeys.map((key) => (
            <label className="dispatch-field" key={key}>
              <span>{key.replaceAll("_", " ")}</span>
              <input
                type="number"
                step="any"
                value={settings[key]}
                disabled={!access.canApprove}
                onChange={(event) => {
                  setEdited({
                    ...settings,
                    [key]: Number(event.target.value),
                  });
                }}
              />
            </label>
          ))}
        </div>
        <button
          className="primary"
          type="button"
          disabled={saving || !access.canApprove}
          onClick={() => {
            ask(
              {
                title: "Save settings?",
                message:
                  "The new values apply to the next dispatch, evaluation and improvement round.",
                confirmLabel: "Save settings",
              },
              () => {
                void save();
              },
            );
          }}
        >
          {saving ? "Saving..." : "Save settings"}
        </button>
        {message ? <p role="status">{message}</p> : null}
      </div>
      <div className="panel">
        <h2>Allowed models</h2>
        <table>
          <thead>
            <tr>
              <th>Model</th>
              <th>Reasoning efforts</th>
              <th className="number">Input price</th>
              <th className="number">Output price</th>
            </tr>
          </thead>
          <tbody>
            {data.models.map((model) => (
              <tr key={model.model}>
                <td className="mono">{model.model}</td>
                <td>{model.reasoning_efforts.join(", ")}</td>
                <td className="number">{model.input_price}</td>
                <td className="number">{model.output_price}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="panel">
        <h2>Change history</h2>
        {data.audit.length === 0 ? (
          <p>No setting changes yet.</p>
        ) : (
          <ul>
            {data.audit.map((entry) => (
              <li key={entry.audit_id}>
                {entry.setting_key}: {entry.old_value} to {entry.new_value}
              </li>
            ))}
          </ul>
        )}
      </div>
      {dialog}
    </section>
  );
}
