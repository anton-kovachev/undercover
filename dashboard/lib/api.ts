import type {
  Claim,
  ClaimHistoryEntry,
  ClaimSummary,
  Handler,
  PolicyDetail,
  RunStarted,
  TextDocument,
} from "./types";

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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, init);
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response));
  }
  return (await response.json()) as T;
}

function post<T>(path: string, body?: object): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  listClaims: () => request<ClaimSummary[]>("/claims"),
  getClaim: (id: string) => request<Claim>(`/claims/${id}`),
  getPolicy: (id: string) => request<PolicyDetail>(`/policies/${id}`),
  getClaimHistory: (customerId: string) =>
    request<ClaimHistoryEntry[]>(`/customers/${customerId}/claim-history`),
  listHandlers: () => request<Handler[]>("/handlers"),
  getInstructions: () => request<TextDocument>("/instructions"),
  runAgent: (id: string) => post<RunStarted>(`/claims/${id}/run`),
  signOff: (id: string, handlerId: string) =>
    post<Claim>(`/claims/${id}/sign-off`, { handler_id: handlerId }),
  pay: (id: string, amount: number) =>
    post<object>(`/claims/${id}/payment`, { amount }),
};
