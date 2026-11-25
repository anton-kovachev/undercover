import { useAuth } from "./auth";
import type { Handler } from "./types";

export interface HandlerAccess {
  configured: boolean;
  handler: Handler | null;
  canApprove: boolean;
  reason: string | null;
}

export function describeAccess(
  configured: boolean,
  email: string | null,
  handlers: Handler[],
): HandlerAccess {
  if (!configured) {
    return { configured, handler: null, canApprove: true, reason: null };
  }
  const handler =
    handlers.find(
      (candidate) => candidate.email.toLowerCase() === email?.toLowerCase(),
    ) ?? null;
  if (!handler) {
    return {
      configured,
      handler,
      canApprove: false,
      reason: "Your account is not on the handler list.",
    };
  }
  return {
    configured,
    handler,
    canApprove: handler.can_approve_over_limit,
    reason: handler.can_approve_over_limit
      ? null
      : `${handler.name} cannot sign off payouts over the approval limit.`,
  };
}

export function useHandlerAccess(handlers: Handler[]): HandlerAccess {
  const { configured, session } = useAuth();
  return describeAccess(configured, session?.user.email ?? null, handlers);
}
