"use server";

import type { RunDetail } from "@/lib/api/types";
import { activateRun, approveRun, getRun, rejectRun, type ApiFailure, type ApiResult } from "@/lib/server/agentops";
import { clearSession, getSession } from "@/lib/server/session";
import { parseActivate, parseApprove, parseReject } from "@/lib/decision-form";

/**
 * Human decision + activation Server Actions. Like every action, each one re-checks the session
 * (actions are reachable by direct POST) and sends an allowlisted body with NO identity: the API
 * derives the actor from the access code. Authorization is enforced by the API, not by this UI.
 */

export type DecisionActionState =
  | { status: "idle" }
  | { status: "done"; message: string; run: RunDetail }
  | { status: "error"; message: string; run: RunDetail | null; retryAfter: number | null };

function explain(error: ApiFailure): string {
  if (error.kind === "unreachable") return "Can't reach the AgentOps API. Nothing was changed; try again.";
  switch (error.status) {
    case 401: return "Your session is no longer valid. Sign in again on the dashboard.";
    case 409: return error.message; // e.g. already decided, content changed, not approved, already activated
    case 422: return `The API rejected the request: ${error.message}`;
    case 429: return "Too many requests right now. Wait a moment and try again.";
    case 503: return error.message; // e.g. activation failed and was rolled back
    default: return `The AgentOps API returned an error (HTTP ${error.status}).`;
  }
}

async function finish(runId: string, result: ApiResult<RunDetail>, success: string): Promise<DecisionActionState> {
  if (result.ok) return { status: "done", message: success, run: result.data };
  if (result.error.kind === "http" && result.error.status === 401) await clearSession();
  // On a conflict, show what actually happened (e.g. someone else decided first).
  const fresh = result.error.kind === "http" && result.error.status === 409 ? await getRun(runId) : null;
  return {
    status: "error",
    message: explain(result.error),
    run: fresh?.ok ? fresh.data : null,
    retryAfter: result.error.kind === "http" ? result.error.retryAfter : null,
  };
}

const signedOut: DecisionActionState = {
  status: "error", message: "Sign in with an access code to make decisions.", run: null, retryAfter: null,
};

export async function approveRunAction(_prev: DecisionActionState, form: FormData): Promise<DecisionActionState> {
  const session = await getSession();
  if (!session) return signedOut;
  const parsed = parseApprove(form);
  if (!parsed.ok) return { status: "error", message: parsed.message, run: null, retryAfter: null };
  return finish(parsed.runId, await approveRun(parsed.runId, parsed.body, session.code), "Approved. Activation is now available.");
}

export async function rejectRunAction(_prev: DecisionActionState, form: FormData): Promise<DecisionActionState> {
  const session = await getSession();
  if (!session) return signedOut;
  const parsed = parseReject(form);
  if (!parsed.ok) return { status: "error", message: parsed.message, run: null, retryAfter: null };
  return finish(parsed.runId, await rejectRun(parsed.runId, parsed.body, session.code), "Rejected. This workflow can't be activated.");
}

export async function activateRunAction(_prev: DecisionActionState, form: FormData): Promise<DecisionActionState> {
  const session = await getSession();
  if (!session) return signedOut;
  const parsed = parseActivate(form);
  if (!parsed.ok) return { status: "error", message: parsed.message, run: null, retryAfter: null };
  return finish(parsed.runId, await activateRun(parsed.runId, session.code), "Activated. The audience was synced to mock_crm.");
}
