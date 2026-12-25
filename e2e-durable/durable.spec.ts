import { expect, test } from "@playwright/test";

// This suite runs against a backend in durable mode and the stand-in agent
// service on port 8003 (see playwright.durable.config.ts), so it can prove
// the real sign-off dispatch and resume handoff, not the synchronous demo
// path the plain e2e suite exercises.

test("an approved sign-off dispatches without waiting, then pays within five seconds", async ({
  page,
}) => {
  await page.goto("/claims/CLM-1003");
  await page.getByRole("button", { name: "Run agent" }).click();
  await expect(page.getByText("Waiting for sign-off").first()).toBeVisible();
  await expect(page.getByText("Not paid")).toBeVisible();

  await page.getByLabel("Handler").selectOption({ label: "Dana Whitfield" });
  const approved = Date.now();
  await page.getByRole("button", { name: "Approve and pay" }).click();

  await expect(page.getByText("$3,750.00 paid")).toBeVisible({
    timeout: 5000,
  });
  expect(Date.now() - approved).toBeLessThan(5000);
  await expect(page.getByText("Dana Whitfield", { exact: true })).toBeVisible();
  await expect(page.getByText("Decided", { exact: true })).toBeVisible();
});

test("rejecting a sign-off sends the claim back for review, not payment", async ({
  page,
}) => {
  await page.goto("/claims/CLM-1002");
  await page.getByRole("button", { name: "Run agent" }).click();
  await expect(page.getByText("Waiting for sign-off").first()).toBeVisible();

  await page.getByLabel("Handler").selectOption({ label: "Dana Whitfield" });
  await page
    .getByLabel(/Send-back note/)
    .fill("Please check the policy limit.");
  await page.getByRole("button", { name: "Send back for review" }).click();

  await expect(page.getByText("Please check the policy limit.")).toBeVisible();

  // The stand-in's resumed pass resubmits the same over-limit payout, so it
  // lands back on sign-off rather than paying - proved by reloading until
  // the background resume has settled.
  await expect(async () => {
    await page.reload();
    await expect(page.getByText("Waiting for sign-off").first()).toBeVisible();
  }).toPass({ timeout: 10000 });
  await expect(page.getByText("Not paid")).toBeVisible();
});
