import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => ({
  getCopilotIdentity: vi.fn(),
  listCopilotConversations: vi.fn(),
  getCopilotConversation: vi.fn(),
  createCopilotConversation: vi.fn(),
  startCopilotTurn: vi.fn(),
  listCopilotSteps: vi.fn(),
  answerCopilotConfirmation: vi.fn(),
}));

vi.mock("../lib/api", () => ({
  api: apiMock,
  ApiError: class ApiError extends Error {
    constructor(
      readonly status: number,
      message: string,
    ) {
      super(message);
    }
  },
}));

import { CopilotSidebar } from "./CopilotSidebar";

const conversation = {
  conversation_id: "conversation-1",
  title: "What needs me today?",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const turn = {
  turn_id: "turn-1",
  conversation_id: conversation.conversation_id,
  user_message: "What needs me today?",
  assistant_answer: "See CLM-1001.",
  status: "done",
  started_at: "2026-01-01T00:00:00Z",
  completed_at: "2026-01-01T00:00:03Z",
  model_calls: 2,
  cost: 0.012,
  duration_seconds: 3,
  error: null,
};

const detail = {
  ...conversation,
  turns: [turn],
  confirmations: [],
};

beforeEach(() => {
  window.localStorage.clear();
  vi.clearAllMocks();
  apiMock.getCopilotIdentity.mockResolvedValue({
    handler_id: "HND-1",
    name: "Dana Whitfield",
    can_approve_over_limit: true,
  });
  apiMock.listCopilotConversations.mockResolvedValue([conversation]);
  apiMock.getCopilotConversation.mockResolvedValue(detail);
  apiMock.createCopilotConversation.mockResolvedValue({
    ...turn,
    status: "working",
    assistant_answer: "",
  });
  apiMock.startCopilotTurn.mockResolvedValue({ ...turn, status: "working" });
  apiMock.listCopilotSteps.mockResolvedValue([]);
  apiMock.answerCopilotConfirmation.mockResolvedValue({
    confirmation_id: "confirmation-1",
    status: "cancelled",
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("opens by default, restores newest-first history, and persists collapse choice", async () => {
  render(<CopilotSidebar />);

  expect(
    screen.getByRole("button", { name: "Collapse Copilot" }),
  ).toBeDefined();
  await screen.findByRole("button", {
    name: conversation.title,
  });
  await waitFor(() => {
    expect(
      screen
        .getByRole("button", { name: conversation.title })
        .getAttribute("aria-current"),
    ).toBe("true");
  });
  expect(screen.getByText("Signed in as")).toBeDefined();
  expect(screen.getByText("Dana Whitfield")).toBeDefined();

  fireEvent.click(screen.getByRole("button", { name: "Collapse Copilot" }));
  expect(window.localStorage.getItem("undercover.copilot.open")).toBe("false");
  expect(screen.getByRole("button", { name: "Open Copilot" })).toBeDefined();

  cleanup();
  render(<CopilotSidebar />);
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Open Copilot" })).toBeDefined();
  });
});

it("restores a conversation, renders markdown links, and shows its usage summary", async () => {
  window.localStorage.setItem(
    "undercover.copilot.conversation",
    conversation.conversation_id,
  );
  render(<CopilotSidebar />);

  expect(await screen.findByText("What needs me today?")).toBeDefined();
  const claimLink = await screen.findByRole("link", { name: "CLM-1001" });
  expect(claimLink.getAttribute("href")).toBe("/claims/CLM-1001");
  expect(screen.getByText(/2 model calls/)).toBeDefined();
  expect(apiMock.getCopilotConversation).toHaveBeenCalledWith(
    conversation.conversation_id,
  );
});

it("shows backend confirmation values, disables messaging, and submits cancel", async () => {
  apiMock.getCopilotConversation.mockResolvedValue({
    ...detail,
    confirmations: [
      {
        confirmation_id: "confirmation-1",
        conversation_id: conversation.conversation_id,
        turn_id: "turn-1",
        claim_id: "CLM-1001",
        customer_name: "Maya Patel",
        amount: 1250,
        reason: "The agent held this payout for review.",
        status: "pending",
        answer: null,
        created_at: "2026-01-01T00:00:00Z",
        resolved_at: null,
      },
    ],
  });
  render(<CopilotSidebar />);

  expect(await screen.findByText("Maya Patel")).toBeDefined();
  expect(screen.getByText("$1,250.00")).toBeDefined();
  expect(
    screen.getByRole("button", { name: "Sign off and pay" }),
  ).toBeDefined();
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Ask the Copilot").disabled,
  ).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  await waitFor(() => {
    expect(apiMock.answerCopilotConfirmation).toHaveBeenCalledWith(
      conversation.conversation_id,
      "confirmation-1",
      false,
    );
  });
});

it("submits Enter, preserves Shift+Enter, and polls only while a turn is working", async () => {
  const workingDetail = {
    ...detail,
    turns: [
      {
        ...turn,
        status: "working",
        assistant_answer: "",
        started_at: new Date().toISOString(),
      },
    ],
  };
  apiMock.getCopilotConversation
    .mockResolvedValueOnce(workingDetail)
    .mockResolvedValue(detail);
  render(<CopilotSidebar />);

  await waitFor(
    () => {
      expect(apiMock.getCopilotConversation).toHaveBeenCalledTimes(2);
    },
    { timeout: 3500 },
  );
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Ask the Copilot").disabled,
  ).toBe(false);
  await new Promise<void>((resolve) => {
    window.setTimeout(resolve, 1100);
  });
  expect(apiMock.getCopilotConversation).toHaveBeenCalledTimes(2);

  const composer = screen.getByLabelText("Ask the Copilot");
  fireEvent.change(composer, { target: { value: "Hello" } });
  fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });
  expect(apiMock.createCopilotConversation).not.toHaveBeenCalled();
  fireEvent.keyDown(composer, { key: "Enter", shiftKey: false });
  await waitFor(() => {
    expect(apiMock.startCopilotTurn).toHaveBeenCalledWith(
      conversation.conversation_id,
      "Hello",
    );
  });
});

it("requires a confirmation to be answered before a new message can be sent", async () => {
  apiMock.getCopilotConversation.mockResolvedValue({
    ...detail,
    turns: [{ ...turn, status: "waiting_for_confirmation" }],
    confirmations: [
      {
        confirmation_id: "confirmation-1",
        conversation_id: conversation.conversation_id,
        turn_id: "turn-1",
        claim_id: "CLM-1001",
        customer_name: "Maya Patel",
        amount: 1250,
        reason: "Held for review.",
        status: "pending",
        answer: null,
        created_at: "2026-01-01T00:00:00Z",
        resolved_at: null,
      },
    ],
  });
  render(<CopilotSidebar />);

  expect(
    await screen.findByText(/Answer the confirmation above/),
  ).toBeDefined();
  expect(
    screen.getByLabelText<HTMLTextAreaElement>("Ask the Copilot").disabled,
  ).toBe(true);
});
