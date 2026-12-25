import { expect, test, type Page } from "@playwright/test";
import { BACKEND, invocationOwner } from "./work";

// These tests each start and finish their own improvement round (only one can
// be open at a time), simulating the improver service's API calls directly
// since the e2e harness runs with no agent service and no model. Stop any
// round left open by a failed assertion so later tests are not blocked.
test.afterEach(async ({ request }) => {
  const current = await request.get(
    `${BACKEND}/api/improvement/rounds/current`,
  );
  const round = (await current.json()) as { round_id: string } | null;
  if (round) {
    const stopped = await request.post(
      `${BACKEND}/api/improvement/rounds/${round.round_id}/stop`,
    );
    expect(stopped.ok(), await stopped.text()).toBe(true);
    for (const operation of ["carry_round_on", "work_round"] as const) {
      const invocation = await request.get(
        `${BACKEND}/__e2e/invocations/${operation}/${round.round_id}`,
      );
      if (invocation.ok()) {
        const payload = (await invocation.json()) as { lease_token: string };
        const released = await request.post(`${BACKEND}/api/work/release`, {
          data: {
            kind: "round",
            work_id: round.round_id,
            lease_token: payload.lease_token,
          },
        });
        if (released.ok()) break;
        // A proposal releases its original lease before a review starts.
        expect(released.status()).toBe(409);
      }
    }
  }
});

test("a senior handler approves a proposal and the decision survives a reload", async ({
  page,
  request,
}) => {
  const started = await request.post(`${BACKEND}/api/improvement/rounds`, {
    data: { reason: "Improve accuracy" },
  });
  expect(started.ok()).toBe(true);
  const round = (await started.json()) as { round_id: string };
  const owner = await invocationOwner(
    request,
    "work_round",
    "round",
    round.round_id,
  );

  const proposed = await request.post(
    `${BACKEND}/api/improvement/rounds/${round.round_id}/proposals/configuration`,
    {
      data: {
        instructions: "Decide claims fairly.\nAsk for receipts over $500.",
        model: "openai/gpt-6-luna",
        reasoning_effort: "medium",
        change_summary: "Ask for receipts over $500",
        reason: "Receipts were missed on several claims",
        lease_token: owner.lease_token,
      },
    },
  );
  expect(proposed.ok()).toBe(true);
  const proposal = (await proposed.json()) as { proposal_id: string };

  await page.goto("/improvement");
  await expect(screenHeading(page)).toBeVisible();
  await expect(page.getByText("Proposal awaiting approval")).toBeVisible();
  await expect(
    page.getByText("Ask for receipts over $500", { exact: true }),
  ).toBeVisible();

  await page.getByLabel("Decision note").fill("Looks right, approve it.");
  await page.getByRole("button", { name: "Approve proposal" }).click();
  await page
    .getByRole("alertdialog", { name: "Approve this proposal?" })
    .getByRole("button", { name: "Approve proposal" })
    .click();
  await expect(page.getByText("Proposal approved.")).toBeVisible();

  // With no agent service running, the decision is recorded and waits to be
  // picked up on restart; a reload must still show it, proving the decision
  // is durable rather than held only in memory.
  await page.reload();
  const decided = await request.get(
    `${BACKEND}/api/improvement/proposals/${proposal.proposal_id}`,
  );
  const decidedProposal = (await decided.json()) as { status: string };
  expect(decidedProposal.status).toBe("approved");
});

test("a senior handler rejects a proposal with a reason", async ({
  page,
  request,
}) => {
  const started = await request.post(`${BACKEND}/api/improvement/rounds`, {
    data: { reason: "Improve accuracy" },
  });
  expect(started.ok(), await started.text()).toBe(true);
  const round = (await started.json()) as { round_id: string };
  const owner = await invocationOwner(
    request,
    "work_round",
    "round",
    round.round_id,
  );
  const proposed = await request.post(
    `${BACKEND}/api/improvement/rounds/${round.round_id}/proposals/configuration`,
    {
      data: {
        instructions: "Decide claims fairly.\nDecline anything unclear.",
        model: "openai/gpt-6-luna",
        reasoning_effort: "medium",
        change_summary: "Decline anything unclear",
        reason: "Fewer mistakes on ambiguous claims",
        lease_token: owner.lease_token,
      },
    },
  );
  expect(proposed.ok(), await proposed.text()).toBe(true);

  await page.goto("/improvement");
  await expect(page.getByText("Proposal awaiting approval")).toBeVisible();
  await page
    .getByLabel("Decision note")
    .fill("Too likely to over-decline; try something else.");
  await page.getByRole("button", { name: "Reject proposal" }).click();
  await page
    .getByRole("alertdialog", { name: "Reject this proposal?" })
    .getByRole("button", { name: "Reject proposal" })
    .click();
  await expect(page.getByText("Proposal rejected.")).toBeVisible();
});

test("concluding a round without a clear improvement rolls back the version", async ({
  page,
  request,
}) => {
  const started = await request.post(`${BACKEND}/api/improvement/rounds`, {
    data: { reason: "Improve accuracy" },
  });
  expect(started.ok(), await started.text()).toBe(true);
  const round = (await started.json()) as { round_id: string };
  const owner = await invocationOwner(
    request,
    "work_round",
    "round",
    round.round_id,
  );
  const proposed = await request.post(
    `${BACKEND}/api/improvement/rounds/${round.round_id}/proposals/configuration`,
    {
      data: {
        instructions: "Decide claims fairly.\nTry something new.",
        model: "openai/gpt-6-luna",
        reasoning_effort: "medium",
        change_summary: "Try something new",
        reason: "Exploring an alternative wording",
        lease_token: owner.lease_token,
      },
    },
  );
  expect(proposed.ok(), await proposed.text()).toBe(true);
  const proposal = (await proposed.json()) as { proposal_id: string };
  const decision = await request.post(
    `${BACKEND}/api/improvement/proposals/${proposal.proposal_id}/decision`,
    { data: { approved: true, reason: "Try it" } },
  );
  expect(decision.ok(), await decision.text()).toBe(true);
  const resumedOwner = await invocationOwner(
    request,
    "carry_round_on",
    "round",
    round.round_id,
  );
  const activated = await request.post(
    `${BACKEND}/api/improvement/proposals/${proposal.proposal_id}/activate-review`,
    { data: resumedOwner },
  );
  expect(activated.ok(), await activated.text()).toBe(true);

  // No evaluations were run for the tried version, so nothing is "better"
  // and the rule rolls it back.
  const concluded = await request.post(
    `${BACKEND}/api/improvement/rounds/${round.round_id}/conclude`,
    { data: resumedOwner },
  );
  expect(concluded.ok()).toBe(true);
  const finished = await request.post(
    `${BACKEND}/api/improvement/rounds/${round.round_id}/finish`,
    { data: resumedOwner },
  );
  expect(finished.ok(), await finished.text()).toBe(true);

  await page.goto("/improvement");
  const row = page.locator("tr", { hasText: round.round_id });
  await expect(row).toContainText("rolled_back");

  const configuration = await request.get(`${BACKEND}/api/configuration`);
  const versions = (await configuration.json()) as {
    version: number;
    is_current: boolean;
  }[];
  expect(versions.find((version) => version.is_current)?.version).toBe(1);
});

function screenHeading(page: Page) {
  return page.getByRole("heading", { name: "Improvement", level: 1 });
}
