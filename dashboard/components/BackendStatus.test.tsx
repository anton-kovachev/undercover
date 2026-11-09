import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { BackendStatus } from "./BackendStatus";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows that the backend is up", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("{}")));
  render(<BackendStatus />);
  expect(await screen.findByText("Backend: up")).toBeDefined();
});

it("shows that the backend is down when it answers with an error", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response("{}", { status: 500 })),
  );
  render(<BackendStatus />);
  expect(await screen.findByText("Backend: down")).toBeDefined();
});

it("shows that the backend is down when it is unreachable", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
  render(<BackendStatus />);
  expect(await screen.findByText("Backend: down")).toBeDefined();
});
