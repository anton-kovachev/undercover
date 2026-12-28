"use client";

import { useState } from "react";
import { api, ApiError } from "../lib/api";
import { notifyCopilotActivity } from "../lib/copilotEvents";
import type {
  CopilotConfirmation,
  CopilotConversation,
  CopilotConversationDetail,
} from "../lib/copilotTypes";
import { errorText } from "./useCopilotHistory";

function confirmationError(error: unknown): string {
  if (error instanceof ApiError && error.status === 403) {
    return "You are not authorized to sign off this payout.";
  }
  if (error instanceof ApiError && error.status === 404) {
    return "This confirmation is no longer available.";
  }
  if (error instanceof ApiError && error.status === 409) {
    if (
      /already answered|already been answered|already resolved/i.test(
        error.message,
      )
    ) {
      return "This confirmation has already been answered.";
    }
    return "This confirmation is stale because the claim or turn changed. Reload the conversation before continuing.";
  }
  return errorText(error);
}

interface ActionOptions {
  selectedId: string | null;
  blocked: boolean;
  refreshConversation: (
    conversationId: string,
  ) => Promise<CopilotConversationDetail>;
  setError: (message: string | null) => void;
  setConversations: (conversations: CopilotConversation[]) => void;
  selectConversation: (conversationId: string) => void;
}

export function useCopilotActions({
  selectedId,
  blocked,
  refreshConversation,
  setError,
  setConversations,
  selectConversation,
}: ActionOptions) {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [answering, setAnswering] = useState<string | null>(null);
  const [lastConfirmationAnswer, setLastConfirmationAnswer] =
    useState<CopilotConfirmation | null>(null);

  async function sendMessage(message: string) {
    const normalized = message.trim();
    if (!normalized || blocked || sending) {
      return;
    }
    setSending(true);
    setDraft("");
    setError(null);
    try {
      let conversationId = selectedId;
      if (conversationId) {
        await api.startCopilotTurn(conversationId, normalized);
      } else {
        const created = await api.createCopilotConversation(normalized);
        conversationId = created.conversation_id;
        selectConversation(conversationId);
      }
      const history = await api.listCopilotConversations();
      setConversations(history);
      if (conversationId) {
        await refreshConversation(conversationId);
        notifyCopilotActivity();
      }
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setSending(false);
    }
  }

  async function answerConfirmation(
    confirmation: CopilotConfirmation,
    accepted: boolean,
  ) {
    if (answering) {
      return;
    }
    setAnswering(confirmation.confirmation_id);
    setError(null);
    try {
      const answer = await api.answerCopilotConfirmation(
        confirmation.conversation_id,
        confirmation.confirmation_id,
        accepted,
      );
      setLastConfirmationAnswer(answer);
      await refreshConversation(confirmation.conversation_id);
      notifyCopilotActivity();
      setConversations(await api.listCopilotConversations());
    } catch (cause) {
      setError(confirmationError(cause));
    } finally {
      setAnswering(null);
    }
  }

  return {
    draft,
    setDraft,
    sending,
    answering,
    lastConfirmationAnswer,
    clearLastConfirmationAnswer() {
      setLastConfirmationAnswer(null);
    },
    sendMessage,
    answerConfirmation,
  };
}
