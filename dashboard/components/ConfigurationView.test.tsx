import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { stubFetch } from "../test-data/fakeFetch";
import { ConfigurationView } from "./ConfigurationView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const base = {
  instructions: "text",
  model: "openai/gpt-6-luna",
  reasoning_effort: "low",
  proposed_by: null,
  approved_by: null,
  created_at: "2026-03-01T10:00:00Z",
  approved_at: null,
};

it("lists versions with their status and diff", async () => {
  stubFetch({
    "GET /api/configuration": [
      {
        ...base,
        version: 2,
        change_summary: "Add a rule",
        is_current: true,
        diff: "+ new rule",
      },
      {
        ...base,
        version: 1,
        change_summary: "Initial",
        is_current: false,
        diff: null,
      },
    ],
  });
  render(<ConfigurationView />);

  expect(await screen.findByText("v2")).toBeDefined();
  expect(screen.getByText("current")).toBeDefined();
  expect(screen.getByText("archived")).toBeDefined();
  expect(screen.getByText("View diff")).toBeDefined();
  expect(screen.getByText("+ new rule")).toBeDefined();
  expect(screen.getByText("Initial version")).toBeDefined();
  expect(
    screen.getByRole("link", { name: "Open improvement rounds" }),
  ).toBeDefined();
});

it("says when there are no versions", async () => {
  stubFetch({ "GET /api/configuration": [] });
  render(<ConfigurationView />);
  expect(
    await screen.findByText("No configuration versions yet."),
  ).toBeDefined();
});

it("shows the error when versions cannot be loaded", async () => {
  stubFetch({ "GET /api/configuration": new Error("Backend down") });
  render(<ConfigurationView />);
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Backend down",
  );
});

it("shows a loading state first", () => {
  stubFetch({ "GET /api/configuration": [] });
  render(<ConfigurationView />);
  expect(screen.getByText("Loading configuration...")).toBeDefined();
});
