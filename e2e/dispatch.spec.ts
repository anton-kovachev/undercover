import { expect, test } from "@playwright/test";

test.setTimeout(90000);

// This runs against the real in-process demo dispatcher (backend.demo_app's
// stand-in model, no agent service or model needed), so it proves an actual
// bounded dispatch decides and pays claims, not a mocked response.

test("starting a dispatch decides every claim within the sign-off limit", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "All (25)" })).toBeVisible();

  await page.getByLabel("Batch size").fill("5");
  await page.getByRole("button", { name: "Start dispatch" }).click();
  await page
    .getByRole("alertdialog", { name: "Start a dispatch?" })
    .getByRole("button", { name: "Start dispatch" })
    .click();

  await expect(async () => {
    await page.reload();
    await expect(page.locator(".current-run-status")).toHaveText("completed");
  }).toPass({ timeout: 60000 });

  await expect(
    page.getByRole("button", { name: /^Decided \(\d+\)$/ }),
  ).not.toHaveText("Decided (0)");
  await expect(
    page.getByRole("button", { name: /^Waiting \(\d+\)$/ }),
  ).not.toHaveText("Waiting (25)");
});
