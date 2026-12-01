import "server-only";

import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";
import { cookies } from "next/headers";
import { connection } from "next/server";

import { secureCookies, sessionSecret } from "./env";

/**
 * Session = the user's access code + principal, sealed with AES-256-GCM into an httpOnly,
 * SameSite=Strict cookie. Browser JavaScript can neither read the cookie nor decrypt it; the
 * code is only ever decrypted on this server and sent to the API as a Bearer header.
 */

export const SESSION_COOKIE = "agentops_session";
export const SESSION_TTL_SECONDS = 8 * 60 * 60;

export type Session = { code: string; principal: string };
type Sealed = Session & { exp: number };

function key(secret: string): Buffer {
  return createHash("sha256").update(secret, "utf8").digest();
}

export function seal(session: Session, secret: string, nowMs = Date.now()): string {
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", key(secret), iv);
  const body: Sealed = { ...session, exp: Math.floor(nowMs / 1000) + SESSION_TTL_SECONDS };
  const ciphertext = Buffer.concat([cipher.update(JSON.stringify(body), "utf8"), cipher.final()]);
  return Buffer.concat([iv, cipher.getAuthTag(), ciphertext]).toString("base64url");
}

export function unseal(value: string | undefined, secret: string, nowMs = Date.now()): Session | null {
  if (!value) return null;
  try {
    const raw = Buffer.from(value, "base64url");
    if (raw.length < 12 + 16 + 1) return null;
    const decipher = createDecipheriv("aes-256-gcm", key(secret), raw.subarray(0, 12));
    decipher.setAuthTag(raw.subarray(12, 28));
    const json = Buffer.concat([decipher.update(raw.subarray(28)), decipher.final()]).toString("utf8");
    const data = JSON.parse(json) as Partial<Sealed>;
    if (typeof data.code !== "string" || typeof data.principal !== "string" || typeof data.exp !== "number") {
      return null;
    }
    if (data.exp * 1000 <= nowMs) return null;
    return { code: data.code, principal: data.principal };
  } catch {
    return null; // tampered, wrong key, or malformed
  }
}

export async function getSession(): Promise<Session | null> {
  // Defer to request time BEFORE anything else. Under Cache Components, an early return here (e.g.
  // no secret at build time) made the signed-out header part of the prerendered static shell, which
  // then mismatched signed-in requests (React hydration error #418). The clock read for expiry must
  // also happen at request time.
  await connection();
  const secret = sessionSecret();
  if (!secret) return null;
  return unseal((await cookies()).get(SESSION_COOKIE)?.value, secret, Date.now());
}

export async function setSession(session: Session): Promise<void> {
  const secret = sessionSecret();
  if (!secret) throw new Error("session secret not configured");
  (await cookies()).set(SESSION_COOKIE, seal(session, secret), {
    httpOnly: true,
    sameSite: "strict",
    secure: secureCookies(),
    path: "/",
    maxAge: SESSION_TTL_SECONDS,
  });
}

export async function clearSession(): Promise<void> {
  (await cookies()).delete(SESSION_COOKIE);
}
