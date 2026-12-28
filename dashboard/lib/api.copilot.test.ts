import { afterEach, expect, it, vi } from "vitest";

const authHarness = vi.hoisted(() => ({
  getSession: vi.fn(),
  refreshSession: vi.fn(),
  auth: {} as {
    getSession: ReturnType<typeof vi.fn>;
    refreshSession: ReturnType<typeof vi.fn>;
  },
}));
authHarness.auth.getSession = authHarness.getSession;
authHarness.auth.refreshSession = authHarness.refreshSession;

vi.mock("./supabase", () => ({
  supabase: { auth: authHarness.auth },
}));

import { api } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function fetchResponse() {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ turn_id: "turn-1" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

it("renews a Supabase session with less than 20 minutes left before a message", async () => {
  authHarness.getSession.mockResolvedValue({
    data: {
      session: {
        access_token: "old-token",
        expires_at: Math.floor(Date.now() / 1000) + 19 * 60,
      },
    },
    error: null,
  });
  authHarness.refreshSession.mockResolvedValue({
    data: { session: { access_token: "refreshed-token" } },
    error: null,
  });
  const fetchMock = fetchResponse();

  await api.startCopilotTurn("conversation/a", "Hello");

  expect(authHarness.refreshSession).toHaveBeenCalledOnce();
  const init = fetchMock.mock.calls[0]?.[1] as unknown as RequestInit;
  expect(new Headers(init.headers).get("Authorization")).toBe(
    "Bearer refreshed-token",
  );
  expect(new Headers(init.headers).get("X-Request-ID")).toMatch(
    /^[\da-f-]{36}$/i,
  );
  expect(fetchMock.mock.calls[0]?.[0]).toBe(
    "/api/copilot/conversations/conversation%2Fa/turns",
  );
});

it("does not renew a session with 20 minutes or more remaining", async () => {
  authHarness.getSession.mockResolvedValue({
    data: {
      session: {
        access_token: "current-token",
        expires_at: Math.ceil(Date.now() / 1000) + 21 * 60,
      },
    },
    error: null,
  });
  const fetchMock = fetchResponse();

  await api.answerCopilotConfirmation(
    "conversation-1",
    "confirmation-1",
    false,
  );

  expect(authHarness.refreshSession).not.toHaveBeenCalled();
  const init = fetchMock.mock.calls[0]?.[1] as unknown as RequestInit;
  expect(new Headers(init.headers).get("Authorization")).toBe(
    "Bearer current-token",
  );
});

it("does not send an action when renewal fails", async () => {
  authHarness.getSession.mockResolvedValue({
    data: {
      session: {
        access_token: "old-token",
        expires_at: Math.floor(Date.now() / 1000) + 2 * 60,
      },
    },
    error: null,
  });
  authHarness.refreshSession.mockResolvedValue({
    data: { session: null },
    error: new Error("refresh failed"),
  });
  const fetchMock = fetchResponse();

  await expect(
    api.answerCopilotConfirmation("conversation-1", "confirmation-1", true),
  ).rejects.toThrow("Your sign-in could not be renewed");
  expect(fetchMock).not.toHaveBeenCalled();
});
