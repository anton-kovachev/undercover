"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "../lib/api";
import type { EvaluationSetLabel } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { LoadingOverlay } from "./LoadingOverlay";
import { StatusLabel } from "./StatusLabel";
import { useConfirmDialog } from "./useConfirmDialog";

function percentage(value: number | null): string {
  return value === null ? "-" : `${(value * 100).toFixed(1)}%`;
}

function money(value: number | null): string {
  return value === null
    ? "-"
    : value.toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
      });
}

export function ScoreboardView() {
  const { data: evaluations, error, reload } = useFetch(api.listEvaluations);
  const [setLabel, setSetLabel] = useState<EvaluationSetLabel>("evaluation");
  const [tiny, setTiny] = useState(true);
  const [concurrency, setConcurrency] = useState(5);
  const [message, setMessage] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [stoppingId, setStoppingId] = useState<string | null>(null);
  const { ask, dialog } = useConfirmDialog();

  if (error) {
    return <p role="alert">Could not load evaluations: {error}</p>;
  }
  if (!evaluations) {
    return <p>Loading evaluations</p>;
  }

  async function createEvaluation() {
    setMessage(null);
    setCreating(true);
    try {
      await api.startEvaluation(setLabel, tiny, concurrency);
      setMessage("Evaluation copies created.");
      reload();
    } catch (failure) {
      setMessage(
        failure instanceof Error ? failure.message : "Could not start",
      );
    } finally {
      setCreating(false);
    }
  }

  async function stopEvaluation(evaluationId: string) {
    setMessage(null);
    setStoppingId(evaluationId);
    try {
      await api.stopEvaluation(evaluationId, "Stopped by a handler");
      setMessage(`Evaluation ${evaluationId} stopped.`);
      reload();
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : "Could not stop");
    } finally {
      setStoppingId(null);
    }
  }

  return (
    <section className="page-with-loading">
      {creating && <LoadingOverlay message="Creating evaluation..." />}
      <div className="panel evaluation-controls">
        <div>
          <h2>Run an evaluation</h2>
          <p className="dispatch-description">
            Evaluation copies never change the live claims queue.
          </p>
        </div>
        <div className="dispatch-actions">
          <label className="dispatch-field">
            <span>Set</span>
            <select
              value={setLabel}
              onChange={(event) => {
                setSetLabel(event.target.value as EvaluationSetLabel);
              }}
            >
              <option value="evaluation">Evaluation</option>
              <option value="held_out">Held-out</option>
            </select>
          </label>
          <label className="dispatch-field">
            <span>Size</span>
            <select
              value={tiny ? "tiny" : "whole"}
              onChange={(event) => {
                setTiny(event.target.value === "tiny");
              }}
            >
              <option value="tiny">Tiny (5 claims)</option>
              <option value="whole">Whole set</option>
            </select>
          </label>
          <label className="dispatch-field">
            <span>Concurrency</span>
            <input
              type="number"
              min={1}
              max={25}
              value={concurrency}
              onChange={(event) => {
                setConcurrency(Number(event.target.value));
              }}
            />
          </label>
          <button
            className="primary"
            type="button"
            disabled={creating || concurrency < 1 || concurrency > 25}
            onClick={() => {
              ask(
                {
                  title: "Start an evaluation?",
                  message: `The agent will decide ${tiny ? "5 claims" : "every claim"} of the ${setLabel === "held_out" ? "held-out" : "evaluation"} set as evaluation copies, ${String(concurrency)} at a time. The live queue does not change.`,
                  confirmLabel: "Create evaluation",
                },
                () => {
                  void createEvaluation();
                },
              );
            }}
          >
            {creating ? "Creating..." : "Create evaluation"}
          </button>
        </div>
        {message ? <p role="status">{message}</p> : null}
      </div>
      {dialog}
      {evaluations.length === 0 ? (
        <div className="panel">
          <p>No evaluations yet.</p>
        </div>
      ) : (
        <div className="panel">
          <table>
            <thead>
              <tr>
                <th>Evaluation</th>
                <th>Set</th>
                <th>Status</th>
                <th className="number">Decision accuracy</th>
                <th className="number">Accuracy</th>
                <th className="number">Mistake cost</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {evaluations.map((evaluation) => (
                <tr key={evaluation.evaluation_id}>
                  <td>
                    <Link href={`/scoreboard/${evaluation.evaluation_id}`}>
                      {evaluation.evaluation_id}
                    </Link>
                  </td>
                  <td>{evaluation.set_label}</td>
                  <td>
                    <StatusLabel status={evaluation.status} />
                    {evaluation.status === "stopped" && evaluation.summary && (
                      <p>{evaluation.summary}</p>
                    )}
                  </td>
                  <td className="number">
                    {percentage(evaluation.metrics.decision_accuracy)}
                  </td>
                  <td className="number">
                    {percentage(evaluation.metrics.accuracy)}
                  </td>
                  <td className="number">
                    {money(evaluation.metrics.mistake_cost)}
                  </td>
                  <td>
                    {evaluation.status === "running" ? (
                      <button
                        type="button"
                        disabled={stoppingId === evaluation.evaluation_id}
                        onClick={() => {
                          ask(
                            {
                              title: "Stop this evaluation?",
                              message:
                                "Claims already in progress finish, but no new claims start. It gets no scores.",
                              confirmLabel: "Stop evaluation",
                            },
                            () => {
                              void stopEvaluation(evaluation.evaluation_id);
                            },
                          );
                        }}
                      >
                        {stoppingId === evaluation.evaluation_id
                          ? "Stopping..."
                          : "Stop"}
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
