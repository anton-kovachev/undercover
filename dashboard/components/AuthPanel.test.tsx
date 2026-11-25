import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AuthGate } from "./AuthGate";
import { AuthPanel } from "./AuthPanel";

interface MockAuth {
  configured: boolean;
  loading: boolean;
  session: { user: { email: string } } | null;
  signIn: (email: string, password: string) => Promise<string | null>;
}

const auth = vi.hoisted<MockAuth>(() => ({
  configured: true,
  loading: false,
  session: null,
  signIn: () => Promise.resolve(null),
}));

vi.mock("../lib/auth", () => ({ useAuth: () => auth }));
vi.mock("../lib/supabase", () => ({
  authConfigurationMessage: "Set the Supabase variables.",
}));

afterEach(() => {
  cleanup();
  auth.configured = true;
  auth.loading = false;
  auth.session = null;
  auth.signIn = () => Promise.resolve(null);
});

function fillAndSubmit() {
  fireEvent.change(screen.getByLabelText("Email"), {
    target: { value: "dana@undercover.example" },
  });
  fireEvent.change(screen.getByLabelText("Password"), {
    target: { value: "secret" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

it("signs in with the email and password entered", async () => {
  const signIn = vi.fn(() => Promise.resolve(null));
  auth.signIn = signIn;
  render(<AuthPanel />);
  fillAndSubmit();
  await vi.waitFor(() => {
    expect(signIn).toHaveBeenCalledWith("dana@undercover.example", "secret");
  });
  expect(screen.queryByRole("alert")).toBeNull();
});

it("shows the reason when sign-in fails", async () => {
  auth.signIn = () => Promise.resolve("Invalid login credentials");
  render(<AuthPanel />);
  fillAndSubmit();
  expect((await screen.findByRole("alert")).textContent).toBe(
    "Invalid login credentials",
  );
});

it("says what to set when sign-in is not configured", () => {
  auth.configured = false;
  render(<AuthPanel />);
  expect(screen.getByRole("alert").textContent).toBe(
    "Set the Supabase variables.",
  );
  expect(screen.queryByLabelText("Email")).toBeNull();
});

it("lets everyone in when sign-in is not configured", () => {
  auth.configured = false;
  render(
    <AuthGate>
      <p>Queue</p>
    </AuthGate>,
  );
  expect(screen.getByText("Queue")).toBeDefined();
});

it("waits while the session loads", () => {
  auth.loading = true;
  render(
    <AuthGate>
      <p>Queue</p>
    </AuthGate>,
  );
  expect(screen.getByText("Loading sign-in...")).toBeDefined();
  expect(screen.queryByText("Queue")).toBeNull();
});

it("shows the sign-in form without a session and the page with one", () => {
  const { rerender } = render(
    <AuthGate>
      <p>Queue</p>
    </AuthGate>,
  );
  expect(
    screen.getByRole("heading", { name: "Handler sign-in" }),
  ).toBeDefined();
  expect(screen.queryByText("Queue")).toBeNull();

  auth.session = { user: { email: "dana@undercover.example" } };
  rerender(
    <AuthGate>
      <p>Queue</p>
    </AuthGate>,
  );
  expect(screen.getByText("Queue")).toBeDefined();
});
