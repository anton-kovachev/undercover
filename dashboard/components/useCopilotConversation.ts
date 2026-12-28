"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import type {
  CopilotConversationDetail,
  CopilotStep,
  CopilotTurn,
} from "../lib/copilotTypes";
import { errorText } from "./useCopilotHistory";

interface ConversationBundle {
  detail: CopilotConversationDetail;
  steps: Record<string, CopilotStep[]>;
}

async function loadConversation(
  conversationId: string,
): Promise<ConversationBundle> {
  const detail = await api.getCopilotConversation(conversationId);
  const stepEntries = await Promise.all(
    detail.turns.map(
      async (turn) =>
        [
          turn.turn_id,
          await api.listCopilotSteps(conversationId, turn.turn_id),
        ] as const,
    ),
  );
  return {
    detail,
    steps: Object.fromEntries(stepEntries),
  };
}

function isWorking(turn: CopilotTurn): boolean {
  return turn.status === "working";
}

export function useCopilotConversation(
  selectedId: string | null,
  setError: (message: string | null) => void,
) {
  const [detail, setDetail] = useState<CopilotConversationDetail | null>(null);
  const [steps, setSteps] = useState<Record<string, CopilotStep[]>>({});
  const [loadedId, setLoadedId] = useState<string | null>(null);
  const [workingClock, setWorkingClock] = useState(0);
  const currentDetail =
    detail && selectedId && detail.conversation_id === selectedId
      ? detail
      : null;
  const currentSteps = currentDetail ? steps : {};
  const turns = currentDetail?.turns ?? [];
  const workingTurns = turns.filter(isWorking);
  const working = workingTurns.length > 0;
  const workingTurnKey = workingTurns
    .map((turn) => turn.turn_id)
    .join("\u0000");

  const refreshConversation = useCallback(async (conversationId: string) => {
    const loaded = await loadConversation(conversationId);
    setDetail(loaded.detail);
    setSteps(loaded.steps);
    setLoadedId(conversationId);
    return loaded.detail;
  }, []);

  useEffect(() => {
    if (!selectedId) {
      return;
    }
    let active = true;
    void loadConversation(selectedId)
      .then((loaded) => {
        if (active) {
          setDetail(loaded.detail);
          setSteps(loaded.steps);
          setLoadedId(selectedId);
        }
      })
      .catch((cause: unknown) => {
        if (active) {
          setError(errorText(cause));
          setLoadedId(selectedId);
        }
      });
    return () => {
      active = false;
    };
  }, [selectedId, setError]);

  useEffect(() => {
    if (!selectedId || !working) {
      return;
    }
    const conversationId = selectedId;
    let active = true;
    let timer: number | undefined;
    let inFlight = false;

    async function poll() {
      if (inFlight) {
        return;
      }
      inFlight = true;
      try {
        const fresh = await api.getCopilotConversation(conversationId);
        const activeIds = new Set([
          ...workingTurnKey.split("\u0000").filter(Boolean),
          ...fresh.turns.filter(isWorking).map((turn) => turn.turn_id),
        ]);
        const changedTurns = fresh.turns.filter((turn) =>
          activeIds.has(turn.turn_id),
        );
        const stepEntries = await Promise.all(
          changedTurns.map(
            async (turn) =>
              [
                turn.turn_id,
                await api.listCopilotSteps(conversationId, turn.turn_id),
              ] as const,
          ),
        );
        if (active) {
          setDetail(fresh);
          setSteps((previous) => ({
            ...previous,
            ...Object.fromEntries(stepEntries),
          }));
          setError(null);
        }
      } catch (cause) {
        if (active) {
          setError(errorText(cause));
        }
      } finally {
        inFlight = false;
        if (active) {
          timer = window.setTimeout(() => {
            void poll();
          }, 1000);
        }
      }
    }

    timer = window.setTimeout(() => {
      void poll();
    }, 1000);
    return () => {
      active = false;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, [selectedId, setError, working, workingTurnKey]);

  useEffect(() => {
    if (!working) {
      return;
    }
    const timer = window.setInterval(() => {
      setWorkingClock(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [working]);

  return {
    detail: currentDetail,
    steps: currentSteps,
    turns,
    working,
    workingClock,
    loading: selectedId !== null && loadedId !== selectedId,
    refreshConversation,
  };
}
