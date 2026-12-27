"use client";

import { useSyncExternalStore } from "react";
import { BackendStatus } from "../components/BackendStatus";
import { ClaimView } from "../components/ClaimView";
import { PageHeader } from "../components/PageHeader";
import { QueueView } from "../components/QueueView";
import ScoreboardDetailPage from "./scoreboard/[id]/ScoreboardDetail";

type ExportRoute =
  | { kind: "home" }
  | { kind: "claim"; id: string }
  | { kind: "scoreboard"; id: string }
  | { kind: "not_found" };

function exportRoute(pathname: string): ExportRoute {
  const parts = pathname.split("/").filter(Boolean);
  if (parts.length === 0) {
    return { kind: "home" };
  }
  if (
    parts.length === 2 &&
    (parts[0] === "claims" || parts[0] === "scoreboard") &&
    /^[A-Za-z0-9._-]+$/.test(parts[1])
  ) {
    return parts[0] === "claims"
      ? { kind: "claim", id: parts[1] }
      : { kind: "scoreboard", id: parts[1] };
  }
  return { kind: "not_found" };
}

function subscribeToPathname(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  window.addEventListener("hashchange", onChange);
  return () => {
    window.removeEventListener("popstate", onChange);
    window.removeEventListener("hashchange", onChange);
  };
}

function getPathname(): string {
  return window.location.pathname;
}

function getServerPathname(): string {
  return "/";
}

export default function Home() {
  const pathname = useSyncExternalStore(
    subscribeToPathname,
    getPathname,
    getServerPathname,
  );
  const route = exportRoute(pathname);

  if (route.kind === "claim") {
    return <ClaimView claimId={route.id} />;
  }
  if (route.kind === "scoreboard") {
    return <ScoreboardDetailPage evaluationId={route.id} />;
  }
  if (route.kind === "not_found") {
    return <p role="alert">Page not found.</p>;
  }

  return (
    <div>
      <PageHeader
        title="Claims queue"
        description="Every claim, and where it stands."
      />
      <QueueView />
      <BackendStatus />
    </div>
  );
}
