"use client";

export function LoadingOverlay({ message }: Readonly<{ message: string }>) {
  return (
    <div className="loading-overlay" role="status" aria-live="polite">
      <span aria-hidden="true" className="loading-spinner" />
      <span>{message}</span>
    </div>
  );
}
