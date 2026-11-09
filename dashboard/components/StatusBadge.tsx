import { statusLabel } from "../lib/format";
import type { ClaimStatus } from "../lib/types";

export function StatusBadge({ status }: Readonly<{ status: ClaimStatus }>) {
  return (
    <span className={`badge badge-${status}`} data-status={status}>
      {statusLabel(status)}
    </span>
  );
}
