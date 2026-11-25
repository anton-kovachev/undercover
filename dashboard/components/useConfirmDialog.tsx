"use client";

import { useCallback, useState, type ReactElement } from "react";
import { ConfirmDialog, type ConfirmDialogProps } from "./ConfirmDialog";

type ConfirmRequest = Pick<
  ConfirmDialogProps,
  "title" | "message" | "confirmLabel"
>;

interface PendingConfirmation extends ConfirmRequest {
  onConfirm: () => void;
}

export interface ConfirmControls {
  ask: (request: ConfirmRequest, onConfirm: () => void) => void;
  dialog: ReactElement | null;
}

export function useConfirmDialog(): ConfirmControls {
  const [pending, setPending] = useState<PendingConfirmation | null>(null);

  const ask = useCallback((request: ConfirmRequest, onConfirm: () => void) => {
    setPending({ ...request, onConfirm });
  }, []);

  const dialog = pending ? (
    <ConfirmDialog
      title={pending.title}
      message={pending.message}
      confirmLabel={pending.confirmLabel}
      onCancel={() => {
        setPending(null);
      }}
      onConfirm={() => {
        setPending(null);
        pending.onConfirm();
      }}
    />
  ) : null;

  return { ask, dialog };
}
