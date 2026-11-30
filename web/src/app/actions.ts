"use server";

import type { CreatedRun } from "@/lib/api/types";
import { createRun, whoAmI, type ApiFailure } from "@/lib/server/agentops";
import { sessionSecret } from "@/lib/server/env";
import { clearSession, getSession, setSession } from "@/lib/server/session";
import { parseWorkflowForm } from "@/lib/workflow-form";

/**
 * Server Actions. Next.js checks the Origin header against the host (CSRF) and the session
 * cookie is SameSite=Strict. Every action re-checks the session itself: actions are reachable
 * by direct POST, so the UI showing or hiding a button is never the authorization.
 */

export type SignInState = { error: string | null };
export type CreateWorkflowState =
  | { status: "idle" }
  | { status: "error"; message: string; retryAfter: number | null }
  | { status: "created"; run: CreatedRun };

function explain(error: ApiFailure, context: "sign-in" | "create"): string {
  if (error.kind === "unreachable") return "Can't reach the AgentOps API. Check that it is running, then try again.";
  switch (error.status) {
    case 401:
      return context === "sign-in" ? "That access code isn't valid." : "Your session is no longer valid. Sign in again.";
    case 403:
      return error.message; // e.g. live execution disabled on this server
    case 409:
      return error.message;
    case 422:
      return `The API rejected the request: ${error.message}`;
    case 429:
      return error.message.includes("daily")
        ? error.message
        : "Too many requests right now. Wait a moment and try again.";
    case 503:
      return error.message;
    default:
      return `The AgentOps API returned an error (HTTP ${error.status}).`;
  }
}

export async function signInAction(_prev: SignInState, form: FormData): Promise<SignInState> {
  if (!sessionSecret()) {
    return { error: "Sign-in is disabled: the web server has no AGENTOPS_SESSION_SECRET configured." };
  }
  const code = String(form.get("code") ?? "").trim();
  if (!code) return { error: "Enter your access code." };
  if (code.length > 256) return { error: "That access code isn't valid." };

  const result = await whoAmI(code);
  if (!result.ok) return { error: explain(result.error, "sign-in") };
  await setSession({ code, principal: result.data.principal });
  return { error: null };
}

export async function signOutAction(): Promise<void> {
  await clearSession();
}

export async function createWorkflowAction(_prev: CreateWorkflowState, form: FormData): Promise<CreateWorkflowState> {
  const session = await getSession();
  if (!session) return { status: "error", message: "Sign in with an access code to create workflows.", retryAfter: null };

  const parsed = parseWorkflowForm(form);
  if (!parsed.ok) return { status: "error", message: parsed.message, retryAfter: null };

  const result = await createRun(parsed.body, session.code);
  if (!result.ok) {
    if (result.error.kind === "http" && result.error.status === 401) await clearSession();
    const retryAfter = result.error.kind === "http" ? result.error.retryAfter : null;
    return { status: "error", message: explain(result.error, "create"), retryAfter };
  }
  return { status: "created", run: result.data };
}
