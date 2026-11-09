import { expect, test } from "@playwright/test";

// The tests share one database and run in order, each on its own claims.

test("the dashboard shows the backend is up", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Backend: up")).toBeVisible();
});

test("the queue lists every claim with counts and a status filter", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("row")).toHaveCount(26);
  await expect(page.getByRole("button", { name: "All (25)" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Waiting (25)" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Decided (0)" }).click();
  await expect(page.getByText("No claims with this status.")).toBeVisible();
});

test("running the agent decides and pays a claim under the limit", async ({
  page,
}) => {
  await page.goto("/claims/CLM-1001");
  await page.getByRole("button", { name: "Run agent" }).click();
  await expect(page.getByText("Approved", { exact: true })).toBeVisible();
  await expect(page.getByText("$420.00 paid")).toBeVisible();
  await expect(page.getByText("Decided", { exact: true })).toBeVisible();
  await expect(page.getByText("tool call").first()).toBeVisible();
});

test("a payout over the limit is blocked until a handler signs off", async ({
  page,
}) => {
  await page.goto("/claims/CLM-1003");
  await page.getByRole("button", { name: "Run agent" }).click();
  await expect(page.getByText("Waiting for sign-off").first()).toBeVisible();
  await expect(page.getByText("Not paid")).toBeVisible();
  await expect(page.getByText(/Blocked: payouts over/).first()).toBeVisible();

  await page.getByLabel("Handler").selectOption({ label: "Dana Whitfield" });
  await page.getByRole("button", { name: "Sign off and pay" }).click();
  await expect(page.getByText("$3,800.00 paid")).toBeVisible();
  await expect(page.getByText("Dana Whitfield", { exact: true })).toBeVisible();
  await expect(page.getByText("Decided", { exact: true })).toBeVisible();
});

test("the queue shows the new statuses", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Decided (2)" })).toBeVisible();
});

test("the instructions page is read only", async ({ page }) => {
  await page.goto("/instructions");
  await expect(page.getByText("UnderCover Agent instructions")).toBeVisible();
  await expect(
    page.locator("main textarea, main input, main button"),
  ).toHaveCount(0);
});

test("dark mode uses the dark surface colors", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");
  const background = await page.evaluate(
    () => getComputedStyle(document.body).backgroundColor,
  );
  expect(background).toBe("rgb(4, 35, 46)");
  const text = await page.evaluate(() => getComputedStyle(document.body).color);
  expect(text).toBe("rgb(205, 216, 219)");
});

test("light mode uses the light surface colors", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const background = await page.evaluate(
    () => getComputedStyle(document.body).backgroundColor,
  );
  expect(background).toBe("rgb(240, 244, 245)");
});
