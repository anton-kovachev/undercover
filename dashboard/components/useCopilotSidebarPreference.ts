"use client";

import { useCallback, useSyncExternalStore } from "react";

const SIDEBAR_KEY = "undercover.copilot.open";
const CHANGE_EVENT = "undercover-copilot-sidebar-change";
let fallbackOpen = true;
let storageWriteFailed = false;

function subscribe(listener: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(CHANGE_EVENT, listener);
    window.removeEventListener("storage", listener);
  };
}

function getSnapshot(): boolean {
  try {
    const saved = window.localStorage.getItem(SIDEBAR_KEY);
    if (saved !== null) {
      return saved !== "false";
    }
    return storageWriteFailed ? fallbackOpen : true;
  } catch {
    return fallbackOpen;
  }
}

function getServerSnapshot(): boolean {
  return true;
}

export function useCopilotSidebarPreference() {
  const open = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  const setOpen = useCallback((nextOpen: boolean) => {
    fallbackOpen = nextOpen;
    try {
      window.localStorage.setItem(SIDEBAR_KEY, String(nextOpen));
      storageWriteFailed = false;
    } catch {
      storageWriteFailed = true;
    }
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, []);
  return { open, setOpen };
}
