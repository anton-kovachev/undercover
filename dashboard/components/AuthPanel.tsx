"use client";

import { useState, type SyntheticEvent } from "react";
import { useAuth } from "../lib/auth";
import { authConfigurationMessage } from "../lib/supabase";

export function AuthPanel() {
  const { configured, signIn } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage(null);
    setSubmitting(true);
    const error = await signIn(email, password);
    setMessage(error);
    setSubmitting(false);
  }

  return (
    <main className="auth-page">
      <section className="panel auth-panel">
        <p className="eyebrow">UnderCover claims</p>
        <h1>Handler sign-in</h1>
        <p className="tagline">
          Sign in with your UnderCover handler account to run and approve
          improvement rounds.
        </p>
        {configured ? (
          <form
            onSubmit={(event) => {
              void submit(event);
            }}
          >
            <label className="dispatch-field">
              <span>Email</span>
              <input
                type="email"
                autoComplete="email"
                value={email}
                onChange={(event) => {
                  setEmail(event.target.value);
                }}
                required
              />
            </label>
            <label className="dispatch-field">
              <span>Password</span>
              <input
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(event) => {
                  setPassword(event.target.value);
                }}
                required
              />
            </label>
            <button className="primary" type="submit" disabled={submitting}>
              {submitting ? "Signing in..." : "Sign in"}
            </button>
            {message ? <p role="alert">{message}</p> : null}
          </form>
        ) : (
          <p role="alert">{authConfigurationMessage}</p>
        )}
      </section>
    </main>
  );
}
