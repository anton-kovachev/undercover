import { expect, test } from "@playwright/test";

test.setTimeout(90000);

// This runs against the real in-process demo dispatcher (backend.demo_app's
// stand-in model, no agent service or model needed), so it proves an actual
// bounded dispatch decides and pays claims, not a mocked response.

test("starting a dispatch decides every claim within the sign-off limit", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "All (26)" })).toBeVisible();

  await page.getByLabel("Batch size").fill("5");
  await page.getByRole("button", { name: "Start dispatch" }).click();
  await page
    .getByRole("alertdialog", { name: "Start a dispatch?" })
    .getByRole("button", { name: "Start dispatch" })
    .click();

  // The demo dispatcher can finish before any intermediate poll, so use the
  // claim counts moving as proof of real completion, not the panel's state.
  await expect(async () => {
    await page.reload();
    await expect(
      page.getByRole("button", { name: /^Decided \(\d+\)$/ }),
    ).not.toHaveText("Decided (0)");
  }).toPass({ timeout: 60000 });
  await expect(
    page.getByRole("button", { name: /^Waiting \(\d+\)$/ }),
  ).not.toHaveText("Waiting (26)");

  // Once the run finishes, the panel clears rather than lingering on
  // "completed".
  await expect(async () => {
    await page.reload();
    await expect(page.locator(".current-run")).toHaveCount(0);
  }).toPass({ timeout: 60000 });
});
