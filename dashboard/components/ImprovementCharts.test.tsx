import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { improvementRound } from "../test-data/fixtures";
import { ImprovementCharts } from "./ImprovementCharts";

afterEach(cleanup);

const baseline = {
  accuracy: 0.8,
  average_grade: 2,
  cost_per_claim: 0.01,
  time_per_claim: 10,
};

function rowFor(measure: string): HTMLElement {
  const row = screen.getByText(measure).closest("tr");
  if (!row) {
    throw new Error(`No row for ${measure}`);
  }
  return row;
}

it("shows a positive delta when a higher-is-better measure rises", () => {
  const round = improvementRound({
    before_scores: baseline,
    after_scores: { ...baseline, accuracy: 0.9 },
  });
  render(<ImprovementCharts current={round} rounds={[]} />);
  const cells = within(rowFor("Accuracy")).getAllByRole("cell");
  expect(cells[3].textContent).toBe("+0.1000");
  expect(cells[3].className).toContain("improved");
});

it("shows a positive delta when a lower-is-better measure falls", () => {
  const round = improvementRound({
    before_scores: baseline,
    after_scores: { ...baseline, cost_per_claim: 0.008 },
  });
  render(<ImprovementCharts current={round} rounds={[]} />);
  const cells = within(rowFor("Cost per claim")).getAllByRole("cell");
  expect(cells[3].textContent).toBe("+0.0020");
  expect(cells[3].className).toContain("improved");
});

it("marks a worse score as degraded", () => {
  const round = improvementRound({
    before_scores: baseline,
    after_scores: { ...baseline, time_per_claim: 12, accuracy: 0.7 },
  });
  render(<ImprovementCharts current={round} rounds={[]} />);
  const time = within(rowFor("Time per claim")).getAllByRole("cell")[3];
  const accuracy = within(rowFor("Accuracy")).getAllByRole("cell")[3];
  expect(time.textContent).toBe("-2.0000");
  expect(time.className).toContain("degraded");
  expect(accuracy.className).toContain("degraded");
});

it("shows a dash when a score is missing and accepts alias names", () => {
  const round = improvementRound({
    before_scores: { decision_accuracy: 0.5, grade: 1 },
    after_scores: { decision_accuracy: 0.5 },
  });
  render(<ImprovementCharts current={round} rounds={[]} />);
  const grade = within(rowFor("Average grade")).getAllByRole("cell");
  expect(grade[2].textContent).toBe("-");
  expect(grade[3].textContent).toBe("-");
  const accuracy = within(rowFor("Accuracy")).getAllByRole("cell");
  expect(accuracy[1].textContent).toBe("50.0%");
  expect(accuracy[3].textContent).toBe("+0.0000");
});

it("explains the empty state with no round and no history", () => {
  render(<ImprovementCharts current={null} rounds={[]} />);
  expect(screen.getByText(/Comparison values will appear/)).toBeDefined();
  expect(screen.getByText(/Version history will appear/)).toBeDefined();
  expect(screen.queryByRole("table")).toBeNull();
});

it("labels kept, rolled back and pending versions in the history", () => {
  const rounds = [
    improvementRound({
      round_id: "RND-3",
      tried_version: 4,
      verdict: "pending_review",
      after_scores: { accuracy: 0.5, average_grade: 1.5 },
    }),
    improvementRound({
      round_id: "RND-2",
      tried_version: 3,
      verdict: "rolled_back",
      after_scores: { accuracy: 0.6, average_grade: 1 },
    }),
    improvementRound({
      round_id: "RND-1",
      tried_version: 2,
      verdict: "kept",
      after_scores: { accuracy: 0.9, average_grade: 2.5 },
    }),
    improvementRound({ round_id: "RND-0", tried_version: null }),
    improvementRound({ round_id: "RND-4", tried_version: 5, verdict: null }),
  ];
  render(<ImprovementCharts current={null} rounds={rounds} />);
  const table = screen.getAllByRole("table")[0];
  const body = within(table).getAllByRole("row").slice(1);
  const labels = body.map((row) => within(row).getAllByRole("cell"));
  expect(labels.map((cells) => cells[0].textContent)).toEqual([
    "V5",
    "V2",
    "V3",
    "V4",
  ]);
  expect(labels.map((cells) => cells[3].textContent)).toEqual([
    "Pending",
    "Kept",
    "Rolled back",
    "pending_review",
  ]);
  expect(labels[1][1].textContent).toBe("90.0%");
});
