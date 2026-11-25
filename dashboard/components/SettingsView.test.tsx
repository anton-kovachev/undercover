import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { handlers, platformSettings } from "../test-data/fixtures";
import { stubFetch } from "../test-data/fakeFetch";
import { SettingsView } from "./SettingsView";

const auth = vi.hoisted(() => ({
  configured: true,
  session: null as { user: { email: string } } | null,
}));

vi.mock("../lib/auth", () => ({ useAuth: () => auth }));

afterEach(() => {
  auth.configured = true;
  auth.session = null;
  cleanup();
  vi.unstubAllGlobals();
});

const settingsResponse = {
  settings: platformSettings,
  models: [
    {
      model: "openai/gpt-6-luna",
      reasoning_efforts: ["low", "high"],
      input_price: 1,
      output_price: 2,
    },
  ],
  audit: [],
};

function signInAs(email: string) {
  auth.session = { user: { email } };
}

it("lets a handler who can sign off over the limit change and save settings", async () => {
  signInAs("dana.whitfield@undercover.example");
  const fetchMock = stubFetch({
    "GET /api/settings": settingsResponse,
    "GET /api/handlers": handlers,
    "PUT /api/settings": settingsResponse,
  });
  render(<SettingsView />);

  const limit: HTMLInputElement =
    await screen.findByLabelText("approval limit");
  expect(limit.disabled).toBe(false);
  fireEvent.change(limit, { target: { value: "1500" } });
  fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Save settings",
    }),
  );

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/settings",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ ...platformSettings, approval_limit: 1500 }),
      }),
    );
  });
  expect((await screen.findByRole("status")).textContent).toBe(
    "Settings saved.",
  );
});

it("does not save when the confirmation is cancelled", async () => {
  signInAs("dana.whitfield@undercover.example");
  const fetchMock = stubFetch({
    "GET /api/settings": settingsResponse,
    "GET /api/handlers": handlers,
  });
  render(<SettingsView />);

  fireEvent.click(await screen.findByRole("button", { name: "Save settings" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
    false,
  );
});

it("shows the error when saving fails", async () => {
  signInAs("dana.whitfield@undercover.example");
  stubFetch({
    "GET /api/settings": settingsResponse,
    "GET /api/handlers": handlers,
    "PUT /api/settings": new Error("Limit must be positive"),
  });
  render(<SettingsView />);

  fireEvent.click(await screen.findByRole("button", { name: "Save settings" }));
  fireEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", {
      name: "Save settings",
    }),
  );
  expect((await screen.findByRole("status")).textContent).toBe(
    "Limit must be positive",
  );
});

it("is read only for a handler who cannot sign off over the limit", async () => {
  signInAs("sam.reed@undercover.example");
  stubFetch({
    "GET /api/settings": settingsResponse,
    "GET /api/handlers": handlers,
  });
  render(<SettingsView />);

  const notice = await screen.findByRole("alert");
  expect(notice.textContent).toContain("not change them");
  expect(notice.textContent).toContain("Sam Reed cannot sign off");
  const limit: HTMLInputElement = screen.getByLabelText("approval limit");
  expect(limit.disabled).toBe(true);
  const save: HTMLButtonElement = screen.getByRole("button", {
    name: "Save settings",
  });
  expect(save.disabled).toBe(true);
});

it("stays editable without sign-in and lists models and history", async () => {
  auth.configured = false;
  stubFetch({
    "GET /api/settings": {
      ...settingsResponse,
      audit: [
        {
          audit_id: 1,
          setting_key: "approval_limit",
          old_value: "500",
          new_value: "1000",
          handler_id: "HND-1",
          changed_at: "2026-03-01T10:00:00Z",
        },
      ],
    },
    "GET /api/handlers": handlers,
  });
  render(<SettingsView />);

  const limit: HTMLInputElement =
    await screen.findByLabelText("approval limit");
  expect(limit.disabled).toBe(false);
  expect(screen.getByText("openai/gpt-6-luna")).toBeDefined();
  expect(screen.getByText("approval_limit: 500 to 1000")).toBeDefined();
  expect(screen.queryByText("No setting changes yet.")).toBeNull();
});

it("says when there is no change history", async () => {
  auth.configured = false;
  stubFetch({
    "GET /api/settings": settingsResponse,
    "GET /api/handlers": handlers,
  });
  render(<SettingsView />);
  expect(await screen.findByText("No setting changes yet.")).toBeDefined();
});

it("shows a loading state and then a load error that says what to do", async () => {
  auth.configured = false;
  stubFetch({ "GET /api/handlers": handlers });
  render(<SettingsView />);
  expect(screen.getByText("Loading settings...")).toBeDefined();
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Reload the page",
  );
});
