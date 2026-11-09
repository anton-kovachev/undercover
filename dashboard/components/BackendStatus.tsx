"use client";

import { useEffect, useState } from "react";

type Status = "checking" | "up" | "down";

export function BackendStatus() {
  const [status, setStatus] = useState<Status>("checking");

  useEffect(() => {
    void fetch("/api/health")
      .then((response): Status => (response.ok ? "up" : "down"))
      .catch((): Status => "down")
      .then(setStatus);
  }, []);

  return <p>Backend: {status}</p>;
}
