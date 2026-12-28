import { expect, test, type Page } from "@playwright/test";

async function installCopilotStandIn(page: Page) {
  await page.route("**/api/copilot/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/identity")) {
      await route.fulfill({
        json: {
          handler_id: "HND-E2E",
          name: "Dana Whitfield",
          can_approve_over_limit: true,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/conversations")) {
      await route.fulfill({ json: [] });
      return;
    }
    await route.fulfill({ json: { turns: [], confirmations: [] } });
  });
}

async function installRestoredConversationStandIn(
  page: Page,
  confirmation: Record<string, unknown>,
) {
  let answered = false;
  let completionFetches = 0;
  let acceptedAnswer: boolean | null = null;
  await page.route("**/api/copilot/identity", (route) =>
    route.fulfill({
      json: {
        handler_id: "HND-E2E",
        name: "Dana Whitfield",
        can_approve_over_limit: true,
      },
    }),
  );
  await page.route("**/api/copilot/conversations", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        json: [
          {
            conversation_id: "conversation-1",
            title: "Check this claim",
            created_at: "2026-12-27T20:00:00Z",
            updated_at: "2026-12-27T20:00:03Z",
          },
        ],
      });
      return;
    }

    await route.fulfill({ json: [] });
  });
  await page.route("**/api/copilot/conversations/conversation-1", (route) => {
    let activeTurnStatus = "waiting_for_confirmation";
    if (answered) {
      activeTurnStatus = completionFetches === 0 ? "working" : "done";
      completionFetches += 1;
    }
    return route.fulfill({
      json: {
        conversation_id: "conversation-1",
        title: "Check this claim",
        created_at: "2026-12-27T20:00:00Z",
        updated_at: "2026-12-27T20:00:03Z",
        turns: [
          {
            turn_id: "turn-done",
            conversation_id: "conversation-1",
            user_message: "What happened with CLM-1001?",
            assistant_answer: "The claim is waiting. See **CLM-1001**.",
            status: "done",
            started_at: "2026-12-27T20:00:00Z",
            completed_at: "2026-12-27T20:00:01Z",
            model_calls: 2,
            cost: 0.012,
            duration_seconds: 1,
            error: null,
          },
          {
            turn_id: "turn-waiting",
            conversation_id: "conversation-1",
            user_message: "Sign off on CLM-1002.",
            assistant_answer: "",
            status: activeTurnStatus,
            started_at: "2026-12-27T20:00:02Z",
            completed_at: null,
            model_calls: 1,
            cost: 0.006,
            duration_seconds: 1,
            error: null,
          },
        ],
        confirmations: answered ? [] : [confirmation],
      },
    });
  });
  await page.route(
    "**/api/copilot/conversations/*/turns/*/steps",
    async (route) => {
      if (route.request().url().includes("turn-waiting")) {
        await route.fulfill({ json: [] });
        return;
      }

      await route.fulfill({
        json: [
          {
            step_id: "step-1",
            turn_id: "turn-done",
            sequence_number: 1,
            category: "claims",
            name: "get_claim",
            input: { claim_id: "CLM-1001" },
            output: { status: "done", summary: "Claim is waiting." },
            status: "done",
            started_at: "2026-12-27T20:00:00Z",
            completed_at: "2026-12-27T20:00:01Z",
            duration_seconds: 1,
            error: null,
          },
        ],
      });
    },
  );
  await page.route(
    "**/api/copilot/conversations/*/confirmations/*",
    async (route) => {
      const body = route.request().postDataJSON() as { accepted: boolean };
      acceptedAnswer = body.accepted;
      answered = true;
      await route.fulfill({
        json: {
          ...confirmation,
          status: body.accepted ? "confirmed" : "cancelled",
          answer: body.accepted ? "confirmed" : "cancelled",
          resolved_at: "2026-12-27T20:01:00Z",
        },
      });
    },
  );
  return () => acceptedAnswer;
}

test("Copilot stays open across signed-in dashboard routes", async ({
  page,
}) => {
  await installCopilotStandIn(page);
  const routes = [
    "/",
    "/claims/CLM-1001",
    "/instructions",
    "/scoreboard",
    "/improvement",
    "/configuration",
    "/settings",
  ];

  for (const route of routes) {
    await page.goto(route);
    await expect(
      page.getByRole("complementary", { name: "UnderCover Copilot" }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Collapse Copilot" }),
    ).toBeVisible();
  }
});

test("open sidebar overlays on narrow screens and collapsed choice survives reload", async ({
  page,
}) => {
  await installCopilotStandIn(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  const sidebar = page.getByRole("complementary", {
    name: "UnderCover Copilot",
  });
  await expect(sidebar).toBeVisible();
  expect(
    await sidebar.evaluate((element) => getComputedStyle(element).position),
  ).toBe("fixed");

  await page.getByRole("button", { name: "Collapse Copilot" }).click();
  await expect(
    page.getByRole("button", { name: "Open Copilot" }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Open Copilot" }),
  ).toBeVisible();

  await page.getByRole("button", { name: "Open Copilot" }).click();
  await expect(
    page.getByRole("button", { name: "Collapse Copilot" }),
  ).toBeVisible();
});

test("restores persisted steps and confirmation data and records Cancel", async ({
  page,
}) => {
  const confirmation = {
    confirmation_id: "confirmation-1",
    conversation_id: "conversation-1",
    turn_id: "turn-waiting",
    claim_id: "CLM-1002",
    customer_name: "Maya Patel",
    amount: 1250,
    reason: "The agent held this payout for review.",
    status: "pending",
    answer: null,
    created_at: "2026-12-27T20:00:00Z",
    resolved_at: null,
  };
  const getAcceptedAnswer = await installRestoredConversationStandIn(
    page,
    confirmation,
  );

  await page.goto("/instructions");
  await expect(
    page.getByRole("button", { name: "Check this claim" }),
  ).toHaveAttribute("aria-current", "true");
  await expect(page.getByText("The claim is waiting.")).toBeVisible();
  await expect(page.getByRole("link", { name: "CLM-1001" })).toHaveAttribute(
    "href",
    "/claims/CLM-1001",
  );
  await expect(page.getByText("Maya Patel")).toBeVisible();
  await expect(page.getByText("$1,250.00")).toBeVisible();
  await page.getByText("get claim").click();
  await expect(page.getByText(/"claim_id":"CLM-1001"/)).toBeVisible();
  await expect(page.getByLabel("Ask the Copilot")).toBeDisabled();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("No sign-off was made.")).toBeVisible();
  expect(getAcceptedAnswer()).toBe(false);
  await expect(page.getByLabel("Ask the Copilot")).toBeDisabled();
});

test("refreshes the claim page after a confirmed Copilot turn completes", async ({
  page,
}) => {
  let claimReads = 0;
  const confirmation = {
    confirmation_id: "confirmation-1",
    conversation_id: "conversation-1",
    turn_id: "turn-waiting",
    claim_id: "CLM-1002",
    customer_name: "Maya Patel",
    amount: 1250,
    reason: "The agent held this payout for review.",
    status: "pending",
    answer: null,
    created_at: "2026-12-27T20:00:00Z",
    resolved_at: null,
  };
  const getAcceptedAnswer = await installRestoredConversationStandIn(
    page,
    confirmation,
  );
  await page.route("**/api/claims/CLM-1002", async (route) => {
    if (route.request().method() === "GET") {
      claimReads += 1;
    }
    const response = await route.fetch();
    const claim = (await response.json()) as Record<string, unknown>;
    await route.fulfill({
      response,
      json:
        getAcceptedAnswer() === true
          ? {
              ...claim,
              status: "decided",
              decision: "approve",
              payout: 1250,
              reason: "The payout is within the policy limit.",
              policy_section: "Baggage",
              signed_off_by: "HND-E2E",
              sign_off_status: "approved",
              paid_amount: 1250,
            }
          : claim,
    });
  });
  await page.goto("/claims/CLM-1002");
  await expect(page.getByRole("heading", { name: /CLM-1002/ })).toBeVisible();
  const initialClaimReads = claimReads;

  await page.getByRole("button", { name: "Sign off and pay" }).click();
  await expect(page.getByText("Sign-off was confirmed.")).toBeVisible();
  await expect
    .poll(() => claimReads, { timeout: 5000 })
    .toBeGreaterThan(initialClaimReads);
  const readsAfterAnswer = claimReads;
  await expect
    .poll(() => claimReads, { timeout: 5000 })
    .toBeGreaterThan(readsAfterAnswer);
  await expect(page.getByText("$1,250.00 paid")).toBeVisible();
  expect(getAcceptedAnswer()).toBe(true);
});

test("Copilot sidebar uses the correct surfaces in light and dark mode", async ({
  page,
}) => {
  await installCopilotStandIn(page);
  const sidebar = page.getByRole("complementary", {
    name: "UnderCover Copilot",
  });

  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");
  await expect(sidebar).toBeVisible();
  await expect
    .poll(() =>
      sidebar.evaluate((element) => getComputedStyle(element).backgroundColor),
    )
    .toBe("rgb(0, 0, 0)");
  expect(
    await sidebar.evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(205, 216, 219)");

  await page.emulateMedia({ colorScheme: "light" });
  await expect
    .poll(() =>
      sidebar.evaluate((element) => getComputedStyle(element).backgroundColor),
    )
    .toBe("rgb(255, 255, 255)");
  expect(
    await sidebar.evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(7, 59, 76)");
});
