"use client";

import type { KeyboardEvent, SyntheticEvent } from "react";
import type {
  CopilotConfirmation,
  CopilotConversation,
  CopilotConversationDetail,
  CopilotHandlerIdentity,
  CopilotStep,
} from "../lib/copilotTypes";
import { CopilotConversationPane } from "./CopilotConversationPane";

function titleFor(conversation: CopilotConversation): string {
  return conversation.title || "New conversation";
}

function ConversationHistory({
  loading,
  conversations,
  selectedId,
  onSelect,
}: Readonly<{
  loading: boolean;
  conversations: CopilotConversation[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}>) {
  let body = (
    <p className="copilot-muted">Your conversations will appear here.</p>
  );
  if (loading) {
    body = <p className="copilot-muted">Loading history…</p>;
  } else if (conversations.length > 0) {
    body = (
      <ul>
        {conversations.map((conversation) => (
          <li key={conversation.conversation_id}>
            <button
              type="button"
              className={
                conversation.conversation_id === selectedId ? "is-selected" : ""
              }
              aria-current={
                conversation.conversation_id === selectedId ? "true" : undefined
              }
              onClick={() => {
                onSelect(conversation.conversation_id);
              }}
              title={titleFor(conversation)}
            >
              {titleFor(conversation)}
            </button>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <section className="copilot-history" aria-label="Conversation history">
      <h3>Earlier conversations</h3>
      {body}
    </section>
  );
}

function Composer({
  draft,
  disabled,
  waiting,
  name,
  onChange,
  onSend,
}: Readonly<{
  draft: string;
  disabled: boolean;
  waiting: boolean;
  name: string;
  onChange: (value: string) => void;
  onSend: (message: string) => void;
}>) {
  function submit(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    onSend(draft);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      onSend(draft);
    }
  }

  return (
    <footer className="copilot-footer">
      {waiting && (
        <p className="copilot-compose-note">
          Answer the confirmation above before sending another message.
        </p>
      )}
      <form className="copilot-composer" onSubmit={submit}>
        <label className="visually-hidden" htmlFor="copilot-message">
          Ask the Copilot
        </label>
        <textarea
          id="copilot-message"
          aria-label="Ask the Copilot"
          placeholder="Ask the Copilot"
          value={draft}
          disabled={disabled}
          onChange={(event) => {
            onChange(event.currentTarget.value);
          }}
          onKeyDown={onKeyDown}
          rows={2}
        />
        <button
          className="primary"
          type="submit"
          aria-label="Send message"
          disabled={disabled || !draft.trim()}
        >
          Send
        </button>
      </form>
      <p className="copilot-signed-in">
        Signed in as <strong>{name}</strong>
      </p>
    </footer>
  );
}

export function CopilotSidebarView({
  open,
  setOpen,
  identity,
  conversations,
  selectedId,
  detail,
  steps,
  loadingHistory,
  loadingConversation,
  workingElapsed,
  waitingTurn,
  confirmation,
  answering,
  error,
  draft,
  composerDisabled,
  sending,
  onSelect,
  onNew,
  onAnswer,
  onDraftChange,
  onSend,
}: Readonly<{
  open: boolean;
  setOpen: (open: boolean) => void;
  identity: CopilotHandlerIdentity | null;
  conversations: CopilotConversation[];
  selectedId: string | null;
  detail: CopilotConversationDetail | null;
  steps: Record<string, CopilotStep[]>;
  loadingHistory: boolean;
  loadingConversation: boolean;
  workingElapsed: number;
  waitingTurn: boolean;
  confirmation: CopilotConfirmation | null;
  answering: string | null;
  error: string | null;
  draft: string;
  composerDisabled: boolean;
  sending: boolean;
  onSelect: (id: string) => void;
  onNew: () => void;
  onAnswer: (confirmation: CopilotConfirmation, accepted: boolean) => void;
  onDraftChange: (value: string) => void;
  onSend: (message: string) => void;
}>) {
  return (
    <>
      {open && (
        <button
          className="copilot-backdrop"
          type="button"
          aria-label="Close Copilot"
          onClick={() => {
            setOpen(false);
          }}
        />
      )}
      <aside
        className={`copilot-sidebar ${open ? "is-open" : "is-collapsed"}`}
        aria-label="UnderCover Copilot"
      >
        {open ? (
          <>
            <header className="copilot-header">
              <div>
                <p className="eyebrow">UnderCover</p>
                <h2>Copilot</h2>
              </div>
              <div className="copilot-header-actions">
                <button
                  type="button"
                  className="copilot-new-button"
                  onClick={onNew}
                >
                  New conversation
                </button>
                <button
                  type="button"
                  className="copilot-collapse"
                  aria-label="Collapse Copilot"
                  onClick={() => {
                    setOpen(false);
                  }}
                >
                  <span aria-hidden="true">›</span>
                </button>
              </div>
            </header>
            <ConversationHistory
              loading={loadingHistory}
              conversations={conversations}
              selectedId={selectedId}
              onSelect={onSelect}
            />
            <CopilotConversationPane
              selectedId={selectedId}
              detail={detail}
              steps={steps}
              identity={identity}
              loading={loadingConversation}
              workingElapsed={workingElapsed}
              waitingTurn={waitingTurn}
              confirmation={confirmation}
              answering={answering}
              suggestionsDisabled={sending || composerDisabled}
              error={error}
              onAnswer={onAnswer}
              onSuggestion={(message) => {
                onSend(message);
              }}
            />
            <Composer
              draft={draft}
              disabled={composerDisabled}
              waiting={waitingTurn || confirmation?.status === "pending"}
              name={identity?.name ?? "Handler"}
              onChange={onDraftChange}
              onSend={onSend}
            />
          </>
        ) : (
          <button
            type="button"
            className="copilot-expand"
            aria-label="Open Copilot"
            title="Open Copilot"
            onClick={() => {
              setOpen(true);
            }}
          >
            <span aria-hidden="true">✦</span>
            <span className="visually-hidden">Copilot</span>
          </button>
        )}
      </aside>
    </>
  );
}
