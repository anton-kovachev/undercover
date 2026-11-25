"use client";

import type { ReactElement, ReactNode } from "react";
import { AuthPanel } from "./AuthPanel";
import { useAuth } from "../lib/auth";

export function AuthGate({
  children,
}: Readonly<{ children: ReactNode }>): ReactElement {
  const { configured, loading, session } = useAuth();
  if (!configured) {
    return <>{children}</>;
  }
  if (loading) {
    return <p>Loading sign-in...</p>;
  }
  return session ? <>{children}</> : <AuthPanel />;
}
