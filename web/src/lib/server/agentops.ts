import "server-only";

import { unstable_rethrow } from "next/navigation";

import type {
  ApproveRequest, CreateRunRequest, CreatedRun, PublicConfig, RejectRequest, RunDetail, RunSummary, Timeline,
} from "@/lib/api/types";
import { isRunId } from "@/lib/run-id";
import { apiBaseUrl } from "./env";

/**
 * Server-side client for the AgentOps FastAPI service. This is the only place the web app talks
 * to the API, and the only place an access code is attached (as a Bearer header, server-side).
 */

const TIMEOUT_MS = 10_000;

export type ApiFailure =
  | { kind: "unreachable"; message: string }
  | { kind: "http"; status: number; message: string; retryAfter: number | null };

export type ApiResult<T> = { ok: true; status: number; data: T } | { ok: false; error: ApiFailure };

type Options = { method?: "GET" | "POST"; body?: unknown; accessCode?: string; fetchImpl?: typeof fetch };

function describeDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI 422: [{loc: [...], msg}]; submitted values are never echoed by the API.
    return detail
      .map((d) => {
        const loc = Array.isArray(d?.loc) ? d.loc.filter((p: unknown) => p !== "body").join(".") : "";
        return loc ? `${loc}: ${d?.msg ?? "invalid"}` : String(d?.msg ?? "invalid");
      })
      .join("; ");
  }
  return "Unexpected response from the AgentOps API";
}

export async function apiRequest<T>(path: string, opts: Options = {}): Promise<ApiResult<T>> {
  const doFetch = opts.fetchImpl ?? fetch;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.accessCode) headers.Authorization = `Bearer ${opts.accessCode}`;

  let res: Response;
  try {
    res = await doFetch(`${apiBaseUrl()}${path}`, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (err) {
    // A no-store fetch can reject with Next.js control-flow errors (e.g. when a prerender completes while
    // it is pending). Those must propagate so Next can finish the render correctly; catching them would
    // turn framework signals into a fake "API unreachable" result. Network errors and timeouts stay here.
    unstable_rethrow(err);
    return { ok: false, error: { kind: "unreachable", message: "The AgentOps API is unreachable." } };
  }

  let payload: unknown = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }

  if (!res.ok) {
    const retry = Number(res.headers.get("retry-after"));
    const detail = (payload as { detail?: unknown } | null)?.detail;
    return {
      ok: false,
      error: {
        kind: "http",
        status: res.status,
        message: detail === undefined ? `Request failed (HTTP ${res.status})` : describeDetail(detail),
        retryAfter: Number.isFinite(retry) && retry > 0 ? retry : null,
      },
    };
  }
  return { ok: true, status: res.status, data: payload as T };
}

export const getConfig = () => apiRequest<PublicConfig>("/api/config");
export const listRuns = () => apiRequest<RunSummary[]>("/api/runs");
// Run ids are validated before they are interpolated into an API path (no path traversal to FastAPI).
export function getRun(runId: string) {
  if (!isRunId(runId)) throw new Error("invalid run id");
  return apiRequest<RunDetail>(`/api/runs/${runId}`);
}
export function getTimeline(runId: string) {
  if (!isRunId(runId)) throw new Error("invalid run id");
  return apiRequest<Timeline>(`/api/runs/${runId}/timeline`);
}
// Decisions and activation. The acting identity is the access code's principal, resolved by the API;
// it is never sent in a body.
export function approveRun(runId: string, body: ApproveRequest, accessCode: string) {
  if (!isRunId(runId)) throw new Error("invalid run id");
  return apiRequest<RunDetail>(`/api/runs/${runId}/approve`, { method: "POST", body, accessCode });
}
export function rejectRun(runId: string, body: RejectRequest, accessCode: string) {
  if (!isRunId(runId)) throw new Error("invalid run id");
  return apiRequest<RunDetail>(`/api/runs/${runId}/reject`, { method: "POST", body, accessCode });
}
export function activateRun(runId: string, accessCode: string) {
  if (!isRunId(runId)) throw new Error("invalid run id");
  return apiRequest<RunDetail>(`/api/runs/${runId}/activate`, { method: "POST", accessCode });
}
export const whoAmI = (accessCode: string) =>
  apiRequest<{ principal: string }>("/api/whoami", { accessCode });
export const createRun = (body: CreateRunRequest, accessCode: string) =>
  apiRequest<CreatedRun>("/api/runs", { method: "POST", body, accessCode });
