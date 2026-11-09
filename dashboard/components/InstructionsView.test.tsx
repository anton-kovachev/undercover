import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { stubFetch } from "../test-data/fakeFetch";
import { InstructionsView } from "./InstructionsView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows the instructions with no edit controls", async () => {
  stubFetch({ "GET /api/instructions": { text: "Decide each claim." } });
  render(<InstructionsView />);
  expect(await screen.findByText("Decide each claim.")).toBeDefined();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

it("shows an error when they cannot be loaded", async () => {
  stubFetch({});
  render(<InstructionsView />);
  expect(await screen.findByRole("alert")).toBeDefined();
});
