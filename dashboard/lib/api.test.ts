import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";
import { stubFetch } from "../test-data/fakeFetch";

afterEach(() => vi.unstubAllGlobals());

it("gets json from the backend through /api", async () => {
  const fetchMock = stubFetch({ "GET /api/claims": [] });
  expect(await api.listClaims()).toEqual([]);
  expect(fetchMock).toHaveBeenCalledWith("/api/claims", {
    headers: new Headers(),
  });
});

it("posts a sign-off with the handler", async () => {
  const fetchMock = stubFetch({ "POST /api/claims/CLM-1/sign-off": {} });
  await api.signOff("CLM-1", "HND-1");
  const init = fetchMock.mock.calls[0]?.[1];
  expect(init?.body).toBe(JSON.stringify({ handler_id: "HND-1" }));
});

it("posts a payment and a run without a body", async () => {
  const fetchMock = stubFetch({
    "POST /api/claims/CLM-1/payment": {},
    "POST /api/claims/CLM-1/run": {},
  });
  await api.pay("CLM-1", 5);
  await api.runAgent("CLM-1");
  expect(fetchMock.mock.calls[1]?.[1]?.body).toBeUndefined();
});

it("posts a bulk failed-claim retry with concurrency", async () => {
  const fetchMock = stubFetch({
    "POST /api/claims/retry-failed": {
      status: "started",
      retried_count: 2,
      run_id: "RUN-1",
    },
  });
  await api.retryFailed(4);
  expect(fetchMock.mock.calls[0]?.[1]?.body).toBe(
    JSON.stringify({ concurrency: 4 }),
  );
});

it("raises the backend's message on a refusal", async () => {
  stubFetch({ "GET /api/claims/CLM-1": new Error("Claim is busy") });
  await expect(api.getClaim("CLM-1")).rejects.toEqual(
    new ApiError(409, "Claim is busy"),
  );
});

it("falls back to a generic message", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response("not json", { status: 500 })),
  );
  await expect(api.listClaims()).rejects.toThrow("Request failed (500)");
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: [{ msg: "bad" }] }), {
        status: 422,
      }),
    ),
  );
  await expect(api.listClaims()).rejects.toThrow("Request failed (422)");
});
