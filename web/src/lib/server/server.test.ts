// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

import { apiRequest, createRun } from "./agentops";
import { apiBaseUrl, sessionSecret } from "./env";
import { SESSION_TTL_SECONDS, seal, unseal } from "./session";

const SECRET = "s".repeat(32);
const SESSION = { code: "very-secret-access-code", principal: "access:tester" };

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

describe("session sealing", () => {
  it("round-trips and does not contain the code in plaintext", () => {
    const sealed = seal(SESSION, SECRET);
    expect(unseal(sealed, SECRET)).toEqual(SESSION);
    expect(sealed).not.toContain(SESSION.code);
    expect(Buffer.from(sealed, "base64url").toString("latin1")).not.toContain(SESSION.code);
  });

  it("rejects tampering, the wrong key, garbage and expiry", () => {
    const sealed = seal(SESSION, SECRET);
    const raw = Buffer.from(sealed, "base64url");
    raw[raw.length - 1] ^= 1;
    expect(unseal(raw.toString("base64url"), SECRET)).toBeNull();
    expect(unseal(sealed, "x".repeat(32))).toBeNull();
    expect(unseal("not-a-session", SECRET)).toBeNull();
    expect(unseal(undefined, SECRET)).toBeNull();
    const now = Date.now();
    const old = seal(SESSION, SECRET, now);
    expect(unseal(old, SECRET, now + (SESSION_TTL_SECONDS - 1) * 1000)).toEqual(SESSION);
    expect(unseal(old, SECRET, now + (SESSION_TTL_SECONDS + 1) * 1000)).toBeNull();
  });

  it("treats a missing or short secret as not configured (fail closed)", () => {
    vi.stubEnv("AGENTOPS_SESSION_SECRET", "");
    expect(sessionSecret()).toBeNull();
    vi.stubEnv("AGENTOPS_SESSION_SECRET", "short");
    expect(sessionSecret()).toBeNull();
    vi.stubEnv("AGENTOPS_SESSION_SECRET", SECRET);
    expect(sessionSecret()).toBe(SECRET);
  });
});

describe("API client", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("uses AGENTOPS_API_URL and rejects non-http URLs", () => {
    vi.stubEnv("AGENTOPS_API_URL", "http://api.internal:9000/ignored-path");
    expect(apiBaseUrl()).toBe("http://api.internal:9000");
    vi.stubEnv("AGENTOPS_API_URL", "file:///etc/passwd");
    expect(() => apiBaseUrl()).toThrow();
  });

  it("only attaches Authorization when an access code is given", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, []));
    await apiRequest("/api/runs", { fetchImpl });
    await apiRequest("/api/whoami", { fetchImpl, accessCode: "abc" });
    const [, anon] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    const [, authed] = fetchImpl.mock.calls[1] as unknown as [string, RequestInit];
    expect((anon.headers as Record<string, string>).Authorization).toBeUndefined();
    expect((authed.headers as Record<string, string>).Authorization).toBe("Bearer abc");
    expect(anon.cache).toBe("no-store");
  });

  it("maps errors: 422 details, 429 Retry-After, non-JSON bodies, network failure", async () => {
    const r422 = await apiRequest("/x", { fetchImpl: async () => jsonResponse(422, { detail: [{ loc: ["body", "goal"], msg: "too long" }] }) });
    expect(r422).toEqual({ ok: false, error: { kind: "http", status: 422, message: "goal: too long", retryAfter: null } });

    const r429 = await apiRequest("/x", { fetchImpl: async () => jsonResponse(429, { detail: "rate limit exceeded (mutation)" }, { "Retry-After": "12" }) });
    expect(r429.ok === false && r429.error.kind === "http" && r429.error.retryAfter).toBe(12);

    const r500 = await apiRequest("/x", { fetchImpl: async () => new Response("<html>boom</html>", { status: 500 }) });
    expect(r500).toEqual({ ok: false, error: { kind: "http", status: 500, message: "Request failed (HTTP 500)", retryAfter: null } });

    const down = await apiRequest("/x", { fetchImpl: async () => { throw new TypeError("fetch failed"); } });
    expect(down).toEqual({ ok: false, error: { kind: "unreachable", message: "The AgentOps API is unreachable." } });
    // A timeout is a genuine failure too: reported, not thrown.
    const slow = await apiRequest("/x", { fetchImpl: async () => { throw new DOMException("The operation was aborted due to timeout", "TimeoutError"); } });
    expect(slow).toEqual({ ok: false, error: { kind: "unreachable", message: "The AgentOps API is unreachable." } });
  });

  it("sends exactly the allowlisted create body", async () => {
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      calls.push([url, init]);
      return jsonResponse(202, { run_id: "r1", execution_mode: "simulated", status: "queued" });
    });
    const res = await createRun({ mode: "simulated", scenario: "approve" }, "code-1");
    expect(res).toMatchObject({ ok: true, status: 202 });
    expect(calls[0][0]).toMatch(/\/api\/runs$/);
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ mode: "simulated", scenario: "approve" });
  });
});

describe("API client and Next.js control flow", () => {
  it("rethrows Next.js framework errors from fetch instead of reporting the API as unreachable", async () => {
    // What Next.js rejects a pending no-store fetch with when a prerender completes (digest-tagged).
    const prerenderDone = Object.assign(new Error("During prerendering, fetch() rejects when the prerender is complete."),
      { digest: "HANGING_PROMISE_REJECTION" });
    await expect(apiRequest("/api/config", { fetchImpl: async () => { throw prerenderDone; } })).rejects.toBe(prerenderDone);
    // notFound()/redirect() style router errors are framework signals as well.
    const routerSignal = Object.assign(new Error("NEXT_HTTP_ERROR_FALLBACK;404"), { digest: "NEXT_HTTP_ERROR_FALLBACK;404" });
    await expect(apiRequest("/api/config", { fetchImpl: async () => { throw routerSignal; } })).rejects.toBe(routerSignal);
  });
});

describe("getSession (request-time)", () => {
  it("defers to request time before anything else, even with no secret configured", async () => {
    // Regression: an early return before any request-time API let Next prerender the signed-out
    // header into the static shell, causing a hydration mismatch for signed-in users.
    const { connection } = await import("next/server");
    const { getSession } = await import("./session");
    vi.mocked(connection).mockClear();
    vi.stubEnv("AGENTOPS_SESSION_SECRET", "");
    expect(await getSession()).toBeNull();
    expect(connection).toHaveBeenCalledTimes(1);
  });
});
