import { expect, type APIRequestContext } from "@playwright/test";

export const BACKEND = "http://127.0.0.1:8100";

export interface WorkOwner {
  kind: "dispatch" | "round";
  work_id: string;
  lease_token: string;
}

export async function invocationOwner(
  request: APIRequestContext,
  operation: "work_run" | "work_round" | "carry_round_on",
  kind: WorkOwner["kind"],
  workId: string,
): Promise<WorkOwner> {
  const response = await request.get(
    `${BACKEND}/__e2e/invocations/${operation}/${workId}`,
  );
  expect(response.ok(), await response.text()).toBe(true);
  const payload = (await response.json()) as { lease_token: string };
  return { kind, work_id: workId, lease_token: payload.lease_token };
}

export async function startHeldDispatch(request: APIRequestContext) {
  const mode = await request.post(`${BACKEND}/__e2e/dispatch-mode`, {
    data: { hold: true },
  });
  expect(mode.ok(), await mode.text()).toBe(true);
  const started = await request.post(`${BACKEND}/api/dispatches`, {
    data: { concurrency: 2 },
  });
  expect(started.ok(), await started.text()).toBe(true);
  const { run_id } = (await started.json()) as { run_id: string };
  const owner = await invocationOwner(request, "work_run", "dispatch", run_id);
  const response = await request.get(`${BACKEND}/api/runs/${run_id}`);
  expect(response.ok(), await response.text()).toBe(true);
  const run = (await response.json()) as {
    run_id: string;
    claim_cap: number;
    todos: { claim_id: string }[];
  };
  return { run, owner };
}
