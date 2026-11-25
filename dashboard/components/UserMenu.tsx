"use client";

import { useAuth } from "../lib/auth";
import Link from "next/link";

export function UserMenu() {
  const { configured, session, signOut } = useAuth();
  if (!configured) {
    return <Link href="/login">Handler sign-in</Link>;
  }
  if (!session) {
    return null;
  }
  return (
    <div className="user-menu">
      <span>{session.user.email}</span>
      <button
        type="button"
        onClick={() => {
          void signOut();
        }}
      >
        Sign out
      </button>
    </div>
  );
}
