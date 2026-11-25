import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { stubFetch } from "../test-data/fakeFetch";
import { ScoreboardView } from "./ScoreboardView";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("starts an evaluation on the chosen set and size after confirmation", async () => {
  const fetchMock = stubFetch({
    "GET /api/evaluations": [],
    "POST /api/evaluations/run": { status: "started", evaluation_id: "EVL-1" },
  });
  render(<ScoreboardView />);

  expect(await screen.findByText("No evaluations yet.")).toBeDefined();
  fireEvent.change(screen.getByLabelText("Set"), {
    target: { value: "held_out" },
  });
  fireEvent.change(screen.getByLabelText("Size"), {
    target: { value: "whole" },
  });
  fireEvent.change(screen.getByLabelText("Concurrency"), {
    target: { value: "4" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Create evaluation" }));

  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("every claim of the held-out set");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Create evaluation" }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/evaluations/run",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          set_label: "held_out",
          tiny: false,
          concurrency: 4,
        }),
      }),
    );
  });
});

it("defaults to the tiny evaluation set and can be cancelled", async () => {
  const fetchMock = stubFetch({ "GET /api/evaluations": [] });
  render(<ScoreboardView />);

  fireEvent.click(
    await screen.findByRole("button", { name: "Create evaluation" }),
  );
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("5 claims of the evaluation set");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(
    false,
  );
});
