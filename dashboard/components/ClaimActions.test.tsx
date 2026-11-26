import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { stubFetch } from "../test-data/fakeFetch";
import { fullClaim, handlers, signOffClaim } from "../test-data/fixtures";
import { AuthProvider } from "../lib/auth";
import { SignOffPanel } from "./ClaimActions";

function noop(): void {
  // onBusyChange isn't under test here.
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("pays immediately when sign-off settles synchronously", async () => {
  const claim = fullClaim(signOffClaim);
  stubFetch({
    "POST /api/claims/CLM-1003/sign-off": { ...claim, status: "decided" },
    "POST /api/claims/CLM-1003/payment": { amount: claim.payout },
  });
  const onDone = vi.fn();

  render(
    <AuthProvider>
      <SignOffPanel
        claim={claim}
        handlers={handlers}
        onDone={onDone}
        onBusyChange={noop}
      />
    </AuthProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Approve and pay" }));

  await waitFor(() => {
    expect(onDone).toHaveBeenCalled();
  });
});

it("polls the claim until a durable sign-off finishes paying, without paying again", async () => {
  const claim = fullClaim(signOffClaim);
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method === "POST" && url.endsWith("/sign-off")) {
      return new Response(JSON.stringify({ ...claim, status: "in_progress" }), {
        status: 200,
      });
    }
    if (method === "GET" && url.endsWith("/claims/CLM-1003")) {
      return new Response(
        JSON.stringify({
          ...claim,
          status: "decided",
          paid_amount: claim.payout,
        }),
        { status: 200 },
      );
    }
    if (method === "POST" && url.endsWith("/payment")) {
      throw new Error("payment should not be requested again");
    }
    return new Response(
      JSON.stringify({ detail: `No route ${method} ${url}` }),
      {
        status: 404,
      },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  const onDone = vi.fn();

  render(
    <AuthProvider>
      <SignOffPanel
        claim={claim}
        handlers={handlers}
        onDone={onDone}
        onBusyChange={noop}
      />
    </AuthProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Approve and pay" }));

  await waitFor(() => {
    expect(onDone).toHaveBeenCalled();
  });
  const paymentCalls = fetchMock.mock.calls.filter(
    ([url, init]) => init?.method === "POST" && url.endsWith("/payment"),
  );
  expect(paymentCalls).toHaveLength(0);
});
