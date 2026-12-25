import { expect, test } from "@playwright/test";
import { BACKEND, startHeldDispatch, type WorkOwner } from "./work";

// The tests share one database and run in order, each on its own claims.
let dispatchOwner: WorkOwner | undefined;

test.afterEach(async ({ request }) => {
  if (dispatchOwner) {
    const cancelled = await request.post(
      `${BACKEND}/api/runs/${dispatchOwner.work_id}/cancel`,
    );
    expect(cancelled.ok(), await cancelled.text()).toBe(true);
    const released = await request.post(`${BACKEND}/api/work/release`, {
      data: dispatchOwner,
    });
    expect(released.ok(), await released.text()).toBe(true);
    dispatchOwner = undefined;
  }
  const mode = await request.post(`${BACKEND}/__e2e/dispatch-mode`, {
    data: { hold: false },
  });
  expect(mode.ok(), await mode.text()).toBe(true);
});

test("the dashboard shows the backend is up", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Backend: up")).toBeVisible();
});

test("the queue and claim detail show the same customer", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Waiting \(/ }).click();
  const row = page.getByRole("row").filter({ hasText: "CLM-1001" });
  await expect(row.getByText("Maya Patel")).toBeVisible();
  await expect(row.getByText("CUS-3001")).toBeVisible();
  await row.getByRole("link", { name: "CLM-1001" }).click();
  const customer = page.locator(".panel").filter({
    has: page.getByRole("heading", { name: "Customer", exact: true }),
  });
  await expect(customer.getByText("Maya Patel")).toBeVisible();
  await expect(customer.getByText("CUS-3001")).toBeVisible();
});

test("customer lookup failure does not hide the queue", async ({ page }) => {
  await page.route("**/api/claims/customer-identities", async (route) => {
    await route.fulfill({
      status: 503,
      json: { detail: "Customer data unavailable" },
    });
  });
  await page.goto("/");
  await expect(
    page.getByText(
      "Could not load customer details: Customer data unavailable",
    ),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "CLM-1001" })).toBeVisible();
});

test("the queue lists every claim with counts and a status filter", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("row")).toHaveCount(27);
  await expect(page.getByRole("button", { name: "All (26)" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Waiting (26)" }),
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
  await expect(page.getByText("$370.00 paid")).toBeVisible();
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
  await page.getByRole("button", { name: "Approve and pay" }).click();
  await expect(page.getByText("$3,750.00 paid")).toBeVisible();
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

test("a capped queue run shows its to-do list and recorded activity", async ({
  page,
  request,
}) => {
  const { run, owner } = await startHeldDispatch(request);
  dispatchOwner = owner;
  expect(run.todos.length).toBeGreaterThan(0);
  expect(run.todos).toHaveLength(run.claim_cap);
  expect(run.claim_cap).toBeLessThanOrEqual(25);
  const second = await request.post(`${BACKEND}/api/dispatches`, {
    data: { concurrency: 1 },
  });
  expect(second.status()).toBe(409);

  const recorded = await request.post(
    `${BACKEND}/api/runs/${run.run_id}/activity`,
    {
      data: {
        claim_id: run.todos[0].claim_id,
        source: "claim_worker",
        kind: "tool_call",
        message: "Searching the policy wording.",
        lease_token: owner.lease_token,
      },
    },
  );
  expect(recorded.ok(), await recorded.text()).toBe(true);

  await page.goto("/");
  await expect(
    page.getByText(`Working up to ${String(run.claim_cap)} claims.`),
  ).toBeVisible();
  for (const todo of run.todos) {
    await expect(
      page.getByRole("link", { name: todo.claim_id }).first(),
    ).toBeVisible();
  }
  await page.getByText("Run activity").click();
  await expect(page.getByText("Searching the policy wording.")).toBeVisible();
});

test("a retried claim returns to the queue with its retry reason", async ({
  page,
  request,
}) => {
  const { run, owner } = await startHeldDispatch(request);
  dispatchOwner = owner;
  const claimId = run.todos[0].claim_id;

  const started = await request.post(
    `${BACKEND}/api/runs/${run.run_id}/claims/${claimId}/start`,
    { data: owner },
  );
  expect(started.ok(), await started.text()).toBe(true);
  const retried = await request.post(
    `${BACKEND}/api/runs/${run.run_id}/claims/${claimId}/retry`,
    {
      data: {
        reason: "The inference provider timed out.",
        lease_token: owner.lease_token,
      },
    },
  );
  expect(retried.ok(), await retried.text()).toBe(true);

  await page.goto("/");
  await expect(page.getByText(/Retry scheduled/)).toBeVisible();
});

test("sources the agent reads for a claim appear on its page", async ({
  page,
  request,
}) => {
  const started = await request.post(
    `${BACKEND}/api/claims/CLM-1010/start-direct`,
  );
  expect(started.ok(), await started.text()).toBe(true);
  const { claim_lease_token: token } = (await started.json()) as {
    claim_lease_token: string;
  };
  try {
    const recorded = await request.post(
      `${BACKEND}/api/claims/CLM-1010/sources`,
      {
        data: {
          source: "wording",
          section_id: "3-trip-delay",
          title: "3. Trip Delay",
          tool: "read_section",
          file: "",
          system: "",
          owner: "",
          reviewed: "",
          claim_lease_token: token,
        },
      },
    );
    expect(recorded.ok(), await recorded.text()).toBe(true);

    await page.goto("/claims/CLM-1010");
    await expect(page.getByText("Context used")).toBeVisible();
    await expect(page.getByText("3. Trip Delay")).toBeVisible();
  } finally {
    const reset = await request.post(`${BACKEND}/api/claims/CLM-1010/reset`);
    expect(reset.ok(), await reset.text()).toBe(true);
  }
});

test("an open circuit breaker pauses new work with a plain-language notice", async ({
  page,
  request,
}) => {
  const { owner } = await startHeldDispatch(request);
  dispatchOwner = owner;

  for (let attempt = 0; attempt < 3; attempt += 1) {
    await request.post(`${BACKEND}/api/breakers/model/failure`, {
      data: { reason: "TimeoutError: no reply" },
    });
  }

  await page.goto("/");
  await expect(page.getByText(/New work is paused/)).toBeVisible();
  await expect(page.getByText(/the AI model provider/)).toBeVisible();

  await request.post(`${BACKEND}/api/breakers/model/success`);
});
