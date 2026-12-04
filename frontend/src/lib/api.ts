import type { ApiErrorBody, Health, PlanRequest, Scenario, TripPlan } from "./types";

/**
 * A failure the UI can act on.
 *
 * The backend sends one error envelope with a stable `code`, so the UI can
 * distinguish "fix your input" from "retry in a moment" without matching on
 * message text. `fieldErrors` is populated for validation failures so messages
 * can be shown against the field that caused them.
 */
export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly fieldErrors: Record<string, string>;

  constructor(code: string, message: string, status: number, fieldErrors: Record<string, string> = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.fieldErrors = fieldErrors;
  }

  /** True when retrying the identical request could reasonably succeed. */
  get isRetryable(): boolean {
    return this.code === "upstream_unavailable" || this.status >= 500;
  }
}

function flattenFieldErrors(detail: unknown): Record<string, string> {
  if (!detail || typeof detail !== "object") return {};
  const out: Record<string, string> = {};
  for (const [field, value] of Object.entries(detail as Record<string, unknown>)) {
    if (Array.isArray(value)) {
      out[field] = value.map(String).join(" ");
    } else if (typeof value === "string") {
      out[field] = value;
    } else if (value && typeof value === "object") {
      // DRF nests non-field errors; surface them under a known key.
      out[field] = Object.values(value as Record<string, unknown>).map(String).join(" ");
    }
  }
  return out;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    // A network-level failure, not an API response. On a sleeping free-tier
    // host this is what a cold start looks like if it exceeds the timeout.
    throw new ApiError(
      "network_error",
      "Could not reach the server. Check your connection and try again.",
      0,
    );
  }

  if (!response.ok) {
    let body: ApiErrorBody | null = null;
    try {
      body = (await response.json()) as ApiErrorBody;
    } catch {
      /* non-JSON error page */
    }
    const error = body?.error;
    const fieldErrors = flattenFieldErrors(error?.detail);
    const nonFieldMessage =
      fieldErrors["non_field_errors"] ?? fieldErrors["detail"] ?? undefined;

    throw new ApiError(
      error?.code ?? "http_error",
      nonFieldMessage ?? error?.message ?? `Request failed (${response.status}).`,
      response.status,
      fieldErrors,
    );
  }

  return (await response.json()) as T;
}

export function planTrip(payload: PlanRequest, signal?: AbortSignal): Promise<TripPlan> {
  return request<TripPlan>("/api/plan/", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function fetchScenarios(): Promise<{ scenarios: Scenario[] }> {
  return request<{ scenarios: Scenario[] }>("/api/scenarios/");
}

export function fetchHealth(signal?: AbortSignal): Promise<Health> {
  return request<Health>("/api/health/", { signal });
}
