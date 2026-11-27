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
            className="auth-form"
            onSubmit={(event) => {
              void submit(event);
            }}
          >
            <label className="auth-field">
              <span>Email</span>
              <input
                type="email"
                autoComplete="email"
                placeholder="you@undercover.example"
                value={email}
                onChange={(event) => {
                  setEmail(event.target.value);
                }}
                required
              />
            </label>
            <label className="auth-field">
              <span>Password</span>
              <input
                type="password"
                autoComplete="current-password"
                placeholder="••••••••"
                value={password}
                onChange={(event) => {
                  setPassword(event.target.value);
                }}
                required
              />
            </label>
            <button
              className="primary auth-submit"
              type="submit"
              disabled={submitting}
            >
              {submitting ? "Signing in..." : "Sign in"}
            </button>
            {message ? (
              <p className="auth-message" role="alert">
                {message}
              </p>
            ) : null}
          </form>
        ) : (
          <p className="auth-message" role="alert">
            {authConfigurationMessage}
          </p>
        )}
      </section>
    </main>
  );
}
