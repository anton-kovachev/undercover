import type {
  Claim,
  ClaimCustomerIdentity,
  ClaimHistoryEntry,
  ClaimSummary,
  ConfigurationVersion,
  DispatchResponse,
  Evaluation,
  EvaluationSetLabel,
  Handler,
  HarnessActivity,
  BreakerState,
  HarnessRun,
  PolicyDetail,
  RunStarted,
  RecipeVersion,
  SettingsResponse,
  TextDocument,
  ImprovementProposal,
  ImprovementRound,
} from "./types";
import type {
  CopilotConfirmation,
  CopilotConversation,
  CopilotConversationDetail,
  CopilotHandlerIdentity,
  CopilotStep,
  CopilotTurn,
} from "./copilotTypes";
import { supabase } from "./supabase";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    return typeof body.detail === "string"
      ? body.detail
      : `Request failed (${String(response.status)})`;
  } catch {
    return `Request failed (${String(response.status)})`;
  }
}

interface RequestOptions {
  refreshIfSoon?: boolean;
}

async function request<T>(
  path: string,
  init?: RequestInit,
  options: RequestOptions = {},
): Promise<T> {
  const headers = new Headers(init?.headers);
  if (path.startsWith("/copilot/")) {
    headers.set("X-Request-ID", crypto.randomUUID());
  }
  if (supabase) {
    const { data, error } = await supabase.auth.getSession();
    if (error) {
      throw new Error(
        "Could not read the current sign-in. Please sign in again.",
      );
    }
    let session = data.session;
    if (
      options.refreshIfSoon &&
      session?.expires_at !== undefined &&
      session.expires_at * 1000 - Date.now() < 20 * 60 * 1000
    ) {
      const refreshed = await supabase.auth.refreshSession();
      if (refreshed.error || !refreshed.data.session) {
        throw new Error(
          "Your sign-in could not be renewed. Please sign in again.",
        );
      }
      session = refreshed.data.session;
    }
    if (session?.access_token) {
      headers.set("Authorization", `Bearer ${session.access_token}`);
    }
  }
  const response = await fetch(`/api${path}`, {
    ...init,
    headers,
  });
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response));
  }
  return (await response.json()) as T;
}

function post<T>(
  path: string,
  body?: object,
  options?: RequestOptions,
): Promise<T> {
  return request<T>(
    path,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    options,
  );
}

const copilotPath = (conversationId: string): string =>
  `/copilot/conversations/${encodeURIComponent(conversationId)}`;

export const api = {
  listClaims: () => request<ClaimSummary[]>("/claims"),
  listClaimCustomerIdentities: () =>
    request<ClaimCustomerIdentity[]>("/claims/customer-identities"),
  getClaimCustomerIdentity: (id: string) =>
    request<ClaimCustomerIdentity>(`/claims/${id}/customer-identity`),
  getClaim: (id: string) => request<Claim>(`/claims/${id}`),
  resetClaim: (id: string) => post<Claim>(`/claims/${id}/reset`),
  resetClaims: (claimIds: string[] = []) =>
    post<{ reset_claim_ids: string[] }>("/claims/reset", {
      claim_ids: claimIds,
    }),
  getPolicy: (id: string) => request<PolicyDetail>(`/policies/${id}`),
  getClaimHistory: (customerId: string) =>
    request<ClaimHistoryEntry[]>(`/customers/${customerId}/claim-history`),
  listHandlers: () => request<Handler[]>("/handlers"),
  getInstructions: () => request<TextDocument>("/instructions"),
  listConfigurations: () => request<ConfigurationVersion[]>("/configuration"),
  createConfigurationVersion: (
    instructions: string,
    model: string,
    reasoningEffort: string,
    changeSummary: string,
  ) =>
    post<ConfigurationVersion>("/configuration", {
      instructions,
      model,
      reasoning_effort: reasoningEffort,
      change_summary: changeSummary,
    }),
  listRecipes: () => request<RecipeVersion[]>("/recipes"),
  createRecipeVersion: (recipe: string, changeSummary: string) =>
    post<RecipeVersion>("/recipes", {
      recipe,
      change_summary: changeSummary,
    }),
  getSettings: () => request<SettingsResponse>("/settings"),
  updateSettings: (settings: SettingsResponse["settings"]) =>
    request<SettingsResponse>("/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    }),
  listBreakers: () => request<BreakerState[]>("/breakers"),
  getCurrentRun: () => request<HarnessRun>("/runs/current"),
  pauseRun: (id: string) => post<HarnessRun>(`/runs/${id}/pause`),
  resumeRun: (id: string, concurrency: number) =>
    post<HarnessRun>(`/runs/${id}/resume`, { concurrency }),
  cancelRun: (id: string) => post<HarnessRun>(`/runs/${id}/cancel`),
  startDispatch: (concurrency: number) =>
    post<DispatchResponse>("/dispatches", { concurrency }),
  listEvaluations: () => request<Evaluation[]>("/evaluations"),
  getEvaluation: (id: string) => request<Evaluation>(`/evaluations/${id}`),
  retryFailed: (concurrency: number) =>
    post<{ status: string; retried_count: number; run_id: string | null }>(
      "/claims/retry-failed",
      { concurrency },
    ),
  startEvaluation: (
    setLabel: EvaluationSetLabel,
    tiny: boolean,
    concurrency: number,
  ) =>
    post<{ status: string; evaluation_id: string }>("/evaluations/run", {
      set_label: setLabel,
      tiny,
      concurrency,
    }),
  stopEvaluation: (id: string, reason: string) =>
    post<Evaluation>(`/evaluations/${id}/stop`, { reason }),
  getRunActivity: (runId: string) =>
    request<HarnessActivity[]>(`/runs/${runId}/activity`),
  runAgent: (id: string) => post<RunStarted>(`/claims/${id}/run`),
  retryAgent: (id: string) => post<RunStarted>(`/claims/${id}/retry`),
  signOff: (id: string, handlerId: string) =>
    post<Claim>(`/claims/${id}/sign-off`, { handler_id: handlerId }),
  rejectSignOff: (id: string, handlerId: string, note: string) =>
    post<Claim>(`/claims/${id}/reject-sign-off`, {
      handler_id: handlerId,
      note,
    }),
  pay: (id: string, amount: number) =>
    post<object>(`/claims/${id}/payment`, { amount }),
  listImprovementRounds: () =>
    request<ImprovementRound[]>("/improvement/rounds"),
  getCurrentImprovementRound: () =>
    request<ImprovementRound | null>("/improvement/rounds/current"),
  getImprovementProposals: (roundId: string) =>
    request<ImprovementProposal[]>(`/improvement/rounds/${roundId}/proposals`),
  startImprovementRound: (reason: string) =>
    post<ImprovementRound>("/improvement/rounds", { reason }),
  stopImprovementRound: (roundId: string) =>
    post<ImprovementRound>(`/improvement/rounds/${roundId}/stop`),
  decideImprovementProposal: (
    proposalId: string,
    approved: boolean,
    reason: string,
  ) =>
    post<ImprovementProposal>(`/improvement/proposals/${proposalId}/decision`, {
      approved,
      reason,
    }),
  getCopilotIdentity: () =>
    request<CopilotHandlerIdentity>("/copilot/identity"),
  listCopilotConversations: () =>
    request<CopilotConversation[]>("/copilot/conversations"),
  getCopilotConversation: (conversationId: string) =>
    request<CopilotConversationDetail>(copilotPath(conversationId)),
  createCopilotConversation: (message: string) =>
    post<CopilotTurn>(
      "/copilot/conversations",
      { message },
      { refreshIfSoon: true },
    ),
  startCopilotTurn: (conversationId: string, message: string) =>
    post<CopilotTurn>(
      `${copilotPath(conversationId)}/turns`,
      { message },
      { refreshIfSoon: true },
    ),
  listCopilotSteps: (conversationId: string, turnId: string) =>
    request<CopilotStep[]>(
      `${copilotPath(conversationId)}/turns/${encodeURIComponent(turnId)}/steps`,
    ),
  answerCopilotConfirmation: (
    conversationId: string,
    confirmationId: string,
    accepted: boolean,
  ) =>
    post<CopilotConfirmation>(
      `${copilotPath(conversationId)}/confirmations/${encodeURIComponent(confirmationId)}`,
      { accepted },
      { refreshIfSoon: true },
    ),
};
