import { statusLabel } from "../lib/format";
import type { ClaimStatus } from "../lib/types";

export function StatusBadge({
  status,
  errorReason,
}: Readonly<{ status: ClaimStatus; errorReason?: string | null }>) {
  return (
    <span
      className={`badge badge-${status}`}
      data-status={status}
      title={
        status === "error" ? (errorReason ?? "Processing failed") : undefined
      }
    >
      {statusLabel(status)}
    </span>
  );
}
