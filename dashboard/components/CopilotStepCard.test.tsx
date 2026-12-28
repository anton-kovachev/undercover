import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { CopilotStepCard } from "./CopilotStepCard";
import type { CopilotStep } from "../lib/copilotTypes";

afterEach(cleanup);

function step(overrides: Partial<CopilotStep> = {}): CopilotStep {
  return {
    step_id: "step-1",
    turn_id: "turn-1",
    sequence_number: 1,
    category: "claims",
    name: "get_claim",
    input: { claim_id: "CLM-1001" },
    output: { status: "done", summary: "Claim status is waiting." },
    status: "done",
    started_at: "2026-12-27T20:00:00Z",
    completed_at: "2026-12-27T20:00:01Z",
    duration_seconds: 1,
    error: null,
    ...overrides,
  };
}

it("shows a working state, category, input, and bounded step details", () => {
  const { container } = render(
    <CopilotStepCard
      step={step({
        status: "working",
        output: {},
        completed_at: null,
        duration_seconds: 0,
      })}
    />,
  );
  expect(screen.getByText("get claim")).toBeDefined();
  expect(screen.getByText("Claim")).toBeDefined();
  expect(screen.getByText(/claim_id CLM-1001/)).toBeDefined();
  expect(container.querySelector(".loading-spinner")).not.toBeNull();

  fireEvent.click(screen.getByText("get claim"));
  expect(screen.getByText("Asked")).toBeDefined();
  expect(screen.getByText("Returned")).toBeDefined();
  expect(screen.getAllByText(/CLM-1001/)).toHaveLength(2);
});

it("highlights mutating actions and displays refusal reasons and context owner", () => {
  const { container } = render(
    <>
      <CopilotStepCard
        step={step({
          step_id: "action-1",
          category: "action",
          name: "start_dispatch",
          status: "refused",
          error: "A dispatch is already running.",
        })}
      />
      <CopilotStepCard
        step={step({
          step_id: "context-1",
          category: "context",
          name: "search_documents",
          output: {
            result: {
              file: "policy_wording.md",
              owner: "Claims",
            },
          },
        })}
      />
    </>,
  );
  expect(container.querySelector("details.is-action")).not.toBeNull();
  fireEvent.click(screen.getByText("start dispatch"));
  expect(screen.getByText("A dispatch is already running.")).toBeDefined();

  fireEvent.click(screen.getByText("search documents"));
  expect(screen.getByText("policy_wording.md")).toBeDefined();
  expect(screen.getByText("Claims")).toBeDefined();
});
