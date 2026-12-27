import { expect, test, type Page } from "@playwright/test";
import {
  customerIdentities,
  fullClaim,
  queue,
  waitingClaim,
} from "../dashboard/test-data/fixtures";
import type {
  Evaluation,
  HarnessActivity,
  HarnessRun,
} from "../dashboard/lib/types";

const COPY_ID = "EVAL-2030-copy-CLM-1001";
const EVALUATION_ID = "EVAL-2030";
const RUN_CLAIM_ID = "EVAL-2030-progress-copy";

const evaluation: Evaluation = {
  evaluation_id: EVALUATION_ID,
  set_label: "evaluation",
  concurrency: 1,
  model: "test-model",
  reasoning_effort: "medium",
  status: "completed",
  created_at: "2026-03-01T10:00:00Z",
  started_at: "2026-03-01T10:00:00Z",
  completed_at: "2026-03-01T10:01:00Z",
  summary: null,
  metrics: {
    decision_accuracy: 1,
    accuracy: 1,
    mistake_cost: 0,
    straight_through_rate: 1,
    model_cost_per_claim: 0,
    time_per_claim: 1,
    whole_run_time: 1,
    average_grade: null,
    grade_coverage: 0,
    judge_cost: 0,
  },
  claims: [
    {
      evaluation_id: EVALUATION_ID,
      copy_claim_id: COPY_ID,
      source_claim_id: waitingClaim.claim_id,
      handler_decision: "approve",
      handler_payout: 300,
      agent_decision: "approve",
      agent_payout: 300,
      agent_reason: "Covered.",
      status: "completed",
      cost: 0,
      duration_seconds: 1,
      miss_classification: null,
    },
  ],
  configuration_version: 1,
};

const activeRun: HarnessRun = {
  run_id: "RUN-STATIC-1",
  status: "running",
  claim_cap: 1,
  summary: null,
  created_at: "2026-03-01T10:00:00Z",
  updated_at: "2026-03-01T10:00:00Z",
  todos: [
    {
      claim_id: RUN_CLAIM_ID,
      status: "in_progress",
      outcome: null,
      created_at: "2026-03-01T10:00:00Z",
      updated_at: "2026-03-01T10:00:00Z",
    },
  ],
};

const activity: HarnessActivity[] = [
  {
    activity_id: 1,
    run_id: activeRun.run_id,
    claim_id: RUN_CLAIM_ID,
    source: "claim_worker",
    kind: "tool_call",
    message: "Reading the claim.",
    created_at: "2026-03-01T10:00:00Z",
  },
];

async function mockApi(page: Page) {
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/claims") {
      await route.fulfill({ json: queue });
    } else if (path === "/api/claims/customer-identities") {
      await route.fulfill({ json: customerIdentities });
    } else if (path === "/api/claims/CLM-1001") {
      await route.fulfill({ json: fullClaim(waitingClaim) });
    } else if (path === `/api/claims/${COPY_ID}`) {
      await route.fulfill({
        json: {
          ...fullClaim({ ...waitingClaim, claim_id: COPY_ID }),
          events: [],
        },
      });
    } else if (path === `/api/claims/${RUN_CLAIM_ID}`) {
      await route.fulfill({
        json: {
          ...fullClaim({ ...waitingClaim, claim_id: RUN_CLAIM_ID }),
          events: [],
        },
      });
    } else if (
      path.startsWith("/api/claims/") &&
      path.endsWith("/customer-identity")
    ) {
      const claimId = path.split("/")[3];
      await route.fulfill({
        json: {
          claim_id: claimId,
          customer_id: "CUS-3001",
          customer_name: "Maya Patel",
        },
      });
    } else if (path === "/api/handlers" || path === "/api/breakers") {
      await route.fulfill({ json: [] });
    } else if (path === "/api/runs/current") {
      await route.fulfill({ json: activeRun });
    } else if (path === `/api/runs/${activeRun.run_id}/activity`) {
      await route.fulfill({ json: activity });
    } else if (path === "/api/evaluations") {
      await route.fulfill({ json: [evaluation] });
    } else if (path === `/api/evaluations/${EVALUATION_ID}`) {
      await route.fulfill({ json: evaluation });
    } else {
      await route.fulfill({ status: 404, json: { detail: "Not Found" } });
    }
  });
}

test("generated claim pages survive direct loads, query strings, and refresh", async ({
  page,
}) => {
  await mockApi(page);
  const response = await page.goto("/claims/CLM-1001?source=queue");
  expect(response?.status()).toBe(200);
  await expect(page.getByRole("heading", { name: /CLM-1001/ })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: /CLM-1001/ })).toBeVisible();
});

test("arbitrary evaluation-copy claims resolve through the exported shell", async ({
  page,
}) => {
  await mockApi(page);
  await page.goto(`/claims/${COPY_ID}/?source=evaluation`);
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();
});

test("progress and activity links open their claim after a static-host reload", async ({
  page,
}) => {
  await mockApi(page);
  await page.goto("/");

  const progressLink = page.getByRole("link", { name: RUN_CLAIM_ID }).first();
  await progressLink.click();
  await expect(page).toHaveURL(new RegExp(`/claims/${RUN_CLAIM_ID}$`));
  await expect(
    page.getByRole("heading", { name: new RegExp(RUN_CLAIM_ID) }),
  ).toBeVisible();

  await page.goBack();
  await page.getByText("Run activity").click();
  await page
    .locator(".run-activity")
    .getByRole("link", { name: RUN_CLAIM_ID })
    .click();
  await expect(page).toHaveURL(new RegExp(`/claims/${RUN_CLAIM_ID}$`));
  await expect(
    page.getByRole("heading", { name: new RegExp(RUN_CLAIM_ID) }),
  ).toBeVisible();
});

test("scoreboard and evaluation-copy links work through back and forward history", async ({
  page,
}) => {
  await mockApi(page);
  await page.goto("/scoreboard");
  await page.getByRole("link", { name: EVALUATION_ID }).click();
  await expect(page).toHaveURL(new RegExp(`/scoreboard/${EVALUATION_ID}$`));
  await expect(
    page.getByRole("heading", { name: EVALUATION_ID }),
  ).toBeVisible();
  await page.getByRole("link", { name: COPY_ID }).click();
  await expect(page).toHaveURL(new RegExp(`/claims/${COPY_ID}$`));
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();

  await page.goBack();
  await expect(
    page.getByRole("heading", { name: EVALUATION_ID }),
  ).toBeVisible();
  await page.goForward();
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();
});

test("missing assets stay 404 and unknown API paths stay JSON 404", async ({
  page,
  request,
}) => {
  await page.goto("/");
  const asset = await request.get("/_next/static/missing-file.js");
  expect(asset.status()).toBe(404);
  expect(await asset.text()).not.toContain("<html>UnderCover</html>");

  const api = await request.get("/api/does-not-exist");
  expect(api.status()).toBe(404);
  expect(api.headers()["content-type"]).toContain("application/json");
});

test("dynamic claims remain usable on a narrow dark-mode viewport", async ({
  page,
}) => {
  await mockApi(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(`/claims/${COPY_ID}`);
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: "Story" })).toBeVisible();
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(
    page.getByRole("heading", { name: new RegExp(COPY_ID) }),
  ).toBeVisible();
});

test("unknown dynamic detail IDs show a not-found message", async ({
  page,
}) => {
  await mockApi(page);
  await page.goto("/claims/UNKNOWN-CLAIM");
  await expect(page.getByText(/Could not load the claim:/)).toBeVisible();
});
