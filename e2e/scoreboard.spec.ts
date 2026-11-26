import { expect, test } from "@playwright/test";

const BASE_METRICS = {
  decision_accuracy: null,
  accuracy: null,
  mistake_cost: null,
  straight_through_rate: null,
  model_cost_per_claim: null,
  time_per_claim: null,
  whole_run_time: null,
  average_grade: null,
  grade_coverage: 0,
  judge_cost: 0,
};

function evaluation(overrides: Record<string, unknown>) {
  return {
    evaluation_id: "EVAL-1",
    set_label: "evaluation",
    concurrency: 5,
    model: "deepseek/deepseek-v4.1-flash",
    reasoning_effort: "low",
    created_at: "2024-01-01T00:00:00Z",
    started_at: "2024-01-01T00:00:00Z",
    completed_at: null,
    summary: null,
    metrics: BASE_METRICS,
    claims: [],
    configuration_version: 1,
    ...overrides,
  };
}

test("the scoreboard lets a handler pick the set and size before confirming", async ({
  page,
}) => {
  await page.route("**/api/evaluations", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.goto("/scoreboard");
  await page
    .locator("label", { hasText: /^Set/ })
    .locator("select")
    .selectOption({ label: "Held-out" });
  await page
    .locator("label", { hasText: /^Size/ })
    .locator("select")
    .selectOption({ label: "Whole set" });
  await page.getByRole("button", { name: "Create evaluation" }).click();

  const dialog = page.getByRole("alertdialog", {
    name: "Start an evaluation?",
  });
  await expect(dialog).toContainText("every claim of the held-out set");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
});

test("a handler can stop a running evaluation", async ({ page }) => {
  const running = evaluation({ status: "running" });
  await page.route("**/api/evaluations", (route) =>
    route.fulfill({ json: [running] }),
  );
  await page.route("**/api/evaluations/EVAL-1/stop", (route) =>
    route.fulfill({ json: { ...running, status: "stopped" } }),
  );
  await page.goto("/scoreboard");

  await expect(page.getByRole("link", { name: "EVAL-1" })).toBeVisible();
  await page.getByRole("button", { name: "Stop" }).click();
  await page
    .getByRole("alertdialog", { name: "Stop this evaluation?" })
    .getByRole("button", { name: "Stop evaluation" })
    .click();

  await expect(page.getByText("Evaluation EVAL-1 stopped.")).toBeVisible();
});

test("the scoreboard reflects a completed evaluation run", async ({ page }) => {
  const completed = evaluation({
    status: "completed",
    completed_at: "2024-01-01T00:05:00Z",
    metrics: {
      ...BASE_METRICS,
      decision_accuracy: 0.92,
      accuracy: 0.88,
      mistake_cost: 140,
    },
  });
  await page.route("**/api/evaluations", (route) =>
    route.fulfill({ json: [completed] }),
  );
  await page.goto("/scoreboard");

  const row = page.getByRole("row", { name: /EVAL-1/ });
  await expect(row).toContainText("completed");
  await expect(row).toContainText("92.0%");
  await expect(row).toContainText("88.0%");
  await expect(row).toContainText("$140.00");
  await expect(row.getByRole("button", { name: "Stop" })).toHaveCount(0);
});
