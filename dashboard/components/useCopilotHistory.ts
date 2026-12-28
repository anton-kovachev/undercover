"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import type {
  CopilotConversation,
  CopilotHandlerIdentity,
} from "../lib/copilotTypes";

export const SELECTED_CONVERSATION_KEY = "undercover.copilot.conversation";

function savedConversationId(): string | null {
  try {
    return window.localStorage.getItem(SELECTED_CONVERSATION_KEY);
  } catch {
    return null;
  }
}

function rememberConversation(conversationId: string | null) {
  try {
    if (conversationId) {
      window.localStorage.setItem(SELECTED_CONVERSATION_KEY, conversationId);
    } else {
      window.localStorage.removeItem(SELECTED_CONVERSATION_KEY);
    }
  } catch {
    // The conversation remains available for the current page lifetime.
  }
}

export function errorText(error: unknown): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "The Copilot could not complete that request. Try again.";
}

export function useCopilotHistory() {
  const [identity, setIdentity] = useState<CopilotHandlerIdentity | null>(null);
  const [conversations, setConversations] = useState<CopilotConversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void Promise.allSettled([
      api.getCopilotIdentity(),
      api.listCopilotConversations(),
    ]).then(([identityResult, historyResult]) => {
      if (!active) {
        return;
      }
      if (identityResult.status === "fulfilled") {
        setIdentity(identityResult.value);
      } else {
        setError(errorText(identityResult.reason));
      }
      if (historyResult.status === "fulfilled") {
        const history = historyResult.value;
        setConversations(history);
        const savedId = savedConversationId();
        const selected = history.find(
          (conversation) => conversation.conversation_id === savedId,
        );
        const initial = selected ?? history.at(0) ?? null;
        if (initial) {
          setSelectedId(initial.conversation_id);
          rememberConversation(initial.conversation_id);
        } else {
          rememberConversation(null);
        }
      } else {
        setError(errorText(historyResult.reason));
      }
      setLoadingHistory(false);
    });

    return () => {
      active = false;
    };
  }, []);

  const selectConversation = useCallback((conversationId: string) => {
    setSelectedId(conversationId);
    setError(null);
    rememberConversation(conversationId);
  }, []);

  const startNewConversation = useCallback(() => {
    setSelectedId(null);
    setError(null);
    rememberConversation(null);
  }, []);

  return {
    identity,
    conversations,
    setConversations,
    selectedId,
    loadingHistory,
    error,
    setError,
    selectConversation,
    startNewConversation,
  };
}
