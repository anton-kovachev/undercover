import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmDialog } from "./ConfirmDialog";

afterEach(cleanup);

function renderDialog() {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  render(
    <ConfirmDialog
      title="Save settings?"
      message="They apply to the next round."
      confirmLabel="Save settings"
      onConfirm={onConfirm}
      onCancel={onCancel}
    />,
  );
  return { onConfirm, onCancel };
}

it("is a labelled modal dialog with focus on the safe choice", () => {
  renderDialog();
  const dialog = screen.getByRole("alertdialog", { name: "Save settings?" });
  expect(dialog.getAttribute("aria-modal")).toBe("true");
  expect(dialog.getAttribute("aria-describedby")).not.toBeNull();
  expect(screen.getByText("They apply to the next round.")).toBeDefined();
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: "Cancel" }),
  );
});

it("confirms with the action button", () => {
  const { onConfirm, onCancel } = renderDialog();
  fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
  expect(onConfirm).toHaveBeenCalledOnce();
  expect(onCancel).not.toHaveBeenCalled();
});

it("cancels with the cancel button and with Escape", () => {
  const { onConfirm, onCancel } = renderDialog();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.keyDown(document, { key: "Enter" });
  expect(onCancel).toHaveBeenCalledTimes(2);
  expect(onConfirm).not.toHaveBeenCalled();
});
