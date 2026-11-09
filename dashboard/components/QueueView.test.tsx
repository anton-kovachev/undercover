import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { queue } from "../test-data/fixtures";
import { stubFetch } from "../test-data/fakeFetch";
import { QueueView } from "./QueueView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows counts per status and filters the table", async () => {
  stubFetch({ "GET /api/claims": queue });
  render(<QueueView />);
  expect(await screen.findByText("All (3)")).toBeDefined();
  expect(screen.getByText("Waiting (1)")).toBeDefined();
  expect(screen.getByText("In progress (0)")).toBeDefined();
  fireEvent.click(screen.getByText("Decided (1)"));
  expect(screen.queryByText("CLM-1001")).toBeNull();
  expect(screen.getByText("CLM-1004")).toBeDefined();
  fireEvent.click(screen.getByText("In progress (0)"));
  expect(screen.getByText("No claims with this status.")).toBeDefined();
});

it("shows an error when the claims cannot be loaded", async () => {
  stubFetch({});
  render(<QueueView />);
  expect((await screen.findByRole("alert")).textContent).toContain("No route");
});
