"use client";

import { useEffect, useState, type ReactElement } from "react";
import type { CopilotStep } from "../lib/copilotTypes";

const CATEGORY: Record<string, { icon: string; label: string }> = {
  claims: { icon: "▣", label: "Claim" },
  customers: { icon: "◉", label: "Customer" },
  policies: { icon: "▤", label: "Policy" },
  context: { icon: "⌕", label: "Context" },
  work: { icon: "↻", label: "Work" },
  memory: { icon: "◇", label: "Memory" },
  action: { icon: "↗", label: "Action" },
  model: { icon: "✦", label: "Copilot" },
  settings: { icon: "⚙", label: "Settings" },
  compliance: { icon: "✓", label: "Compliance" },
};

function getValue(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  if (value === null || typeof value === "undefined") {
    return "";
  }
  try {
    return JSON.stringify(value);
  } catch {
    return "[unavailable]";
  }
}

function bounded(value: unknown): string {
  const text = getValue(value);
  return text.length > 1800 ? `${text.slice(0, 1800)}…` : text;
}

function metadataValue(source: Record<string, unknown>, key: string): string {
  const value = source[key];
  if (typeof value === "string") {
    return value;
  }
  const nested = source.result;
  if (nested && typeof nested === "object" && !Array.isArray(nested)) {
    return metadataValue(nested as Record<string, unknown>, key);
  }
  return "";
}

function StepState({
  step,
  elapsed,
}: Readonly<{ step: CopilotStep; elapsed: number }>): ReactElement {
  if (step.status === "working") {
    return (
      <span className="copilot-step-state-value">
        <span className="loading-spinner" aria-hidden="true" />
        {Math.floor(elapsed)}s
      </span>
    );
  }
  if (step.status === "done") {
    return <span>{step.duration_seconds.toFixed(1)}s</span>;
  }
  return <span>{step.status}</span>;
}

export function CopilotStepCard({ step }: Readonly<{ step: CopilotStep }>) {
  const [now, setNow] = useState(0);
  const working = step.status === "working";
  useEffect(() => {
    if (!working) {
      return;
    }
    const timer = window.setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [working]);

  const category = CATEGORY[step.category] ?? {
    icon: "•",
    label: step.category || "Copilot",
  };
  const inputSummary = Object.entries(step.input)
    .slice(0, 2)
    .map(([name, value]) => `${name} ${getValue(value)}`)
    .join(" · ");
  const started = Date.parse(step.started_at);
  const elapsed =
    working && Number.isFinite(started)
      ? Math.max(0, (now - started) / 1000)
      : step.duration_seconds;
  const reason = step.error ?? metadataValue(step.output, "reason");
  const file = metadataValue(step.output, "file");
  const owner = metadataValue(step.output, "owner");
  const action = step.category === "action";

  return (
    <details
      className={`copilot-step ${action ? "is-action" : ""} status-${step.status}`}
    >
      <summary>
        <span className="copilot-step-icon" aria-hidden="true">
          {category.icon}
        </span>
        <span className="copilot-step-content">
          <span className="copilot-step-heading">
            <strong>{step.name.replaceAll("_", " ")}</strong>
            <span className="copilot-step-category">{category.label}</span>
          </span>
          {inputSummary && (
            <span className="copilot-step-input">{inputSummary}</span>
          )}
        </span>
        <span className="copilot-step-state">
          <StepState step={step} elapsed={elapsed} />
        </span>
      </summary>
      <div className="copilot-step-details">
        {reason && <p className="copilot-step-reason">{reason}</p>}
        {file && (
          <p>
            <strong>File:</strong> {file}
          </p>
        )}
        {owner && (
          <p>
            <strong>Owner:</strong> {owner}
          </p>
        )}
        <p>
          <strong>Asked</strong>
        </p>
        <pre>{bounded(step.input)}</pre>
        <p>
          <strong>Returned</strong>
        </p>
        <pre>{bounded(step.output)}</pre>
      </div>
    </details>
  );
}
