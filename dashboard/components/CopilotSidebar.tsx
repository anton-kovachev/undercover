"use client";

import { useEffect, useRef } from "react";
import type { CopilotConfirmation } from "../lib/copilotTypes";
import { notifyCopilotActivity } from "../lib/copilotEvents";
import { CopilotSidebarView } from "./CopilotSidebarView";
import { useCopilotActions } from "./useCopilotActions";
import { useCopilotConversation } from "./useCopilotConversation";
import { useCopilotHistory } from "./useCopilotHistory";
import { useCopilotSidebarPreference } from "./useCopilotSidebarPreference";

function isAwaitingConfirmation(status: string): boolean {
  return status === "waiting_for_confirmation";
}

function answerForSelectedConversation(
  answer: CopilotConfirmation | null,
  selectedId: string | null,
): CopilotConfirmation | null {
  if (answer === null || selectedId === null) {
    return null;
  }
  if (answer.conversation_id !== selectedId) {
    return null;
  }
  return answer;
}

function composerIsDisabled({
  sending,
  loadingHistory,
  loadingConversation,
  working,
  waiting,
  pendingConfirmation,
}: Readonly<{
  sending: boolean;
  loadingHistory: boolean;
  loadingConversation: boolean;
  working: boolean;
  waiting: boolean;
  pendingConfirmation: CopilotConfirmation | null;
}>): boolean {
  return (
    sending ||
    loadingHistory ||
    loadingConversation ||
    working ||
    waiting ||
    pendingConfirmation !== null
  );
}

function elapsedSeconds(startedAt: string | undefined, now: number): number {
  if (!startedAt) {
    return 0;
  }
  const started = Date.parse(startedAt);
  return Number.isFinite(started)
    ? Math.max(0, Math.floor((now - started) / 1000))
    : 0;
}

export function CopilotSidebar() {
  const preference = useCopilotSidebarPreference();
  const history = useCopilotHistory();
  const conversation = useCopilotConversation(
    history.selectedId,
    history.setError,
  );
  const previousWork = useRef({
    conversationId: history.selectedId,
    working: conversation.working,
  });
  useEffect(() => {
    const previous = previousWork.current;
    if (
      previous.conversationId === history.selectedId &&
      previous.working &&
      !conversation.working
    ) {
      notifyCopilotActivity();
    }
    previousWork.current = {
      conversationId: history.selectedId,
      working: conversation.working,
    };
  }, [conversation.working, history.selectedId]);
  const waitingTurn = conversation.turns.some((turn) =>
    isAwaitingConfirmation(turn.status),
  );
  const pendingConfirmation =
    conversation.detail?.confirmations.find(
      (item) => item.status === "pending",
    ) ?? null;
  const actions = useCopilotActions({
    selectedId: history.selectedId,
    blocked:
      history.loadingHistory ||
      conversation.loading ||
      conversation.working ||
      waitingTurn ||
      pendingConfirmation !== null,
    refreshConversation: conversation.refreshConversation,
    setError: history.setError,
    setConversations: history.setConversations,
    selectConversation: history.selectConversation,
  });
  const confirmation =
    pendingConfirmation ??
    answerForSelectedConversation(
      actions.lastConfirmationAnswer,
      history.selectedId,
    );
  const workingStartedAt = conversation.turns.find(
    (turn) => turn.status === "working",
  )?.started_at;
  const composerDisabled = composerIsDisabled({
    sending: actions.sending,
    loadingHistory: history.loadingHistory,
    loadingConversation: conversation.loading,
    working: conversation.working,
    waiting: waitingTurn,
    pendingConfirmation,
  });

  function chooseConversation(conversationId: string) {
    actions.clearLastConfirmationAnswer();
    history.selectConversation(conversationId);
  }

  function startNewConversation() {
    actions.clearLastConfirmationAnswer();
    history.startNewConversation();
    actions.setDraft("");
  }

  return (
    <CopilotSidebarView
      open={preference.open}
      setOpen={preference.setOpen}
      identity={history.identity}
      conversations={history.conversations}
      selectedId={history.selectedId}
      detail={conversation.detail}
      steps={conversation.steps}
      loadingHistory={history.loadingHistory}
      loadingConversation={conversation.loading}
      workingElapsed={elapsedSeconds(
        workingStartedAt,
        conversation.workingClock,
      )}
      waitingTurn={waitingTurn}
      confirmation={confirmation}
      answering={actions.answering}
      error={history.error}
      draft={actions.draft}
      composerDisabled={composerDisabled}
      sending={actions.sending}
      onSelect={chooseConversation}
      onNew={startNewConversation}
      onAnswer={(item, accepted) => {
        void actions.answerConfirmation(item, accepted);
      }}
      onDraftChange={actions.setDraft}
      onSend={(message) => {
        void actions.sendMessage(message);
      }}
    />
  );
}
