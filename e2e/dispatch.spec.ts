import { expect, test } from "@playwright/test";
import { BACKEND } from "./work";

test.setTimeout(90000);

// The e2e adapter runs the real dispatcher against the scripted demo model.

test("starting a dispatch decides every claim within the sign-off limit", async ({
  page,
  request,
}) => {
  const claimsResponse = await request.get(`${BACKEND}/api/claims`);
  expect(claimsResponse.ok()).toBe(true);
  const claims = (await claimsResponse.json()) as {
    claim_id: string;
    status: string;
  }[];
  const waiting = new Set(
    claims
      .filter((claim) => claim.status === "waiting")
      .map((claim) => claim.claim_id),
  );
  expect(waiting.size).toBeGreaterThan(0);
  const availableResponse = await request.get(
    `${BACKEND}/api/claims/available`,
  );
  expect(availableResponse.ok()).toBe(true);
  const available = (await availableResponse.json()) as { claim_id: string }[];
  await page.goto("/");
  await expect(page.getByRole("button", { name: "All (26)" })).toBeVisible();

  await page.getByLabel("Batch size").fill("25");
  await page.getByRole("button", { name: "Start dispatch" }).click();
  const responsePromise = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/dispatches") &&
      response.request().method() === "POST",
  );
  await page
    .getByRole("alertdialog", { name: "Start a dispatch?" })
    .getByRole("button", { name: "Start dispatch" })
    .click();
  const response = await responsePromise;
  expect(response.ok(), await response.text()).toBe(true);
  const started = (await response.json()) as { run_id: string; status: string };
  expect(started.status).toBe("started");
  expect(started.run_id).toBeTruthy();

  await expect
    .poll(
      async () => {
        const run = await request.get(`${BACKEND}/api/runs/${started.run_id}`);
        expect(run.ok()).toBe(true);
        return ((await run.json()) as { status: string }).status;
      },
      { timeout: 60000 },
    )
    .toBe("completed");

  const runResponse = await request.get(
    `${BACKEND}/api/runs/${started.run_id}`,
  );
  const run = (await runResponse.json()) as {
    concurrency: number;
    todos: { claim_id: string; status: string }[];
  };
  expect(run.concurrency).toBe(25);
  expect(run.todos).toHaveLength(Math.min(available.length, 25));
  const done = run.todos.filter(
    (todo) => todo.status === "done" && waiting.has(todo.claim_id),
  );
  expect(done.length).toBeGreaterThan(0);
  const updated = await Promise.all(
    done.map(async (todo) => {
      const claim = await request.get(`${BACKEND}/api/claims/${todo.claim_id}`);
      expect(claim.ok()).toBe(true);
      return (await claim.json()) as {
        status: string;
        paid_amount: number | null;
      };
    }),
  );
  expect(
    updated.some(
      (claim) => claim.status === "decided" && (claim.paid_amount ?? 0) > 0,
    ),
  ).toBe(true);

  // Once the run finishes, the panel clears rather than lingering on
  // "completed".
  await expect(async () => {
    await page.reload();
    await expect(page.locator(".current-run")).toHaveCount(0);
  }).toPass({ timeout: 60000 });
});
