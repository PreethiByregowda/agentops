import "server-only";

/**
 * Server-only configuration. None of these are NEXT_PUBLIC_, so Next.js never inlines them
 * into browser bundles (scripts/check-client-bundle.mjs verifies this after every build).
 */
const DEFAULT_API_URL = "http://127.0.0.1:8000";
export const MIN_SECRET_LENGTH = 32;

export function apiBaseUrl(): string {
  const raw = process.env.AGENTOPS_API_URL || DEFAULT_API_URL;
  const url = new URL(raw); // throws on garbage
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("AGENTOPS_API_URL must be http(s)");
  }
  return url.origin;
}

/** The session-cookie encryption secret, or null if missing/too short (sign-in then fails closed). */
export function sessionSecret(): string | null {
  const secret = process.env.AGENTOPS_SESSION_SECRET;
  return secret && secret.length >= MIN_SECRET_LENGTH ? secret : null;
}

export function secureCookies(): boolean {
  return process.env.NODE_ENV === "production";
}
