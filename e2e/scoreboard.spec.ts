import { expect, test } from "@playwright/test";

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
