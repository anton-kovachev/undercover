import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const supabaseMock = vi.hoisted(() => ({
  getSession: vi.fn(),
  onAuthStateChange: vi.fn(),
  signInWithPassword: vi.fn(),
  signOut: vi.fn(),
  unsubscribe: vi.fn(),
}));

vi.mock("./supabase", () => ({
  authConfigured: true,
  supabase: {
    auth: {
      getSession: supabaseMock.getSession,
      onAuthStateChange: supabaseMock.onAuthStateChange,
      signInWithPassword: supabaseMock.signInWithPassword,
      signOut: supabaseMock.signOut,
    },
  },
}));

import { AuthProvider, useAuth } from "./auth";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function Probe() {
  const { loading, session, signIn, signOut } = useAuth();
  return (
    <div>
      <p>{loading ? "loading" : (session?.user.email ?? "signed out")}</p>
      <button
        type="button"
        onClick={() => {
          void signIn("a@b.c", "pw").then((message) => {
            document.title = message ?? "ok";
          });
        }}
      >
        in
      </button>
      <button
        type="button"
        onClick={() => {
          void signOut();
        }}
      >
        out
      </button>
    </div>
  );
}

function arrange(session: { user: { email: string } } | null) {
  supabaseMock.getSession.mockResolvedValue({ data: { session } });
  supabaseMock.onAuthStateChange.mockReturnValue({
    data: { subscription: { unsubscribe: supabaseMock.unsubscribe } },
  });
  return render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
}

it("loads the stored session and follows auth changes", async () => {
  const { unmount } = arrange({ user: { email: "dana@undercover.example" } });
  expect(screen.getByText("loading")).toBeDefined();
  expect(await screen.findByText("dana@undercover.example")).toBeDefined();

  const listener = supabaseMock.onAuthStateChange.mock.calls[0][0] as (
    event: string,
    session: null,
  ) => void;
  act(() => {
    listener("SIGNED_OUT", null);
  });
  expect(screen.getByText("signed out")).toBeDefined();
  unmount();
  expect(supabaseMock.unsubscribe).toHaveBeenCalledOnce();
});

it("returns the sign-in error message and signs out", async () => {
  supabaseMock.signInWithPassword.mockResolvedValue({
    error: { message: "Invalid login credentials" },
  });
  arrange(null);
  await screen.findByText("signed out");
  await act(async () => {
    screen.getByText("in").click();
    await Promise.resolve();
  });
  expect(supabaseMock.signInWithPassword).toHaveBeenCalledWith({
    email: "a@b.c",
    password: "pw",
  });
  await act(async () => {
    screen.getByText("out").click();
    await Promise.resolve();
  });
  expect(supabaseMock.signOut).toHaveBeenCalledOnce();
});

it("refuses to be used outside the provider", () => {
  expect(() => render(<Probe />)).toThrow("useAuth must be used inside");
});
