"use client";

import { useCallback, useEffect, useState } from "react";

export interface FetchState<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
}

const POLL_MS = 1500;
const NEVER_POLL = () => false;

export function useFetch<T>(
  load: () => Promise<T>,
  keepPolling: (data: T) => boolean = NEVER_POLL,
): FetchState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    load().then(
      (result) => {
        if (!active) {
          return;
        }
        setData(result);
        setError(null);
        if (keepPolling(result)) {
          timer = setTimeout(() => {
            setTick((count) => count + 1);
          }, POLL_MS);
        }
      },
      (failure: unknown) => {
        if (active) {
          setError(
            failure instanceof Error ? failure.message : "Request failed",
          );
        }
      },
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [load, keepPolling, tick]);

  const reload = useCallback(() => {
    setTick((count) => count + 1);
  }, []);
  return { data, error, reload };
}
