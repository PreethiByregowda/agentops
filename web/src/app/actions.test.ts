// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";

// In-memory stand-in for next/headers cookies().
const jar = new Map<string, { value: string; options?: Record<string, unknown> }>();
vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => (jar.has(name) ? { name, value: jar.get(name)!.value } : undefined),
    set: (name: string, value: string, options?: Record<string, unknown>) => jar.set(name, { value, options }),
    delete: (name: string) => jar.delete(name),
  }),
}));

import { createWorkflowAction, signInAction, signOutAction } from "./actions";
import { SESSION_COOKIE } from "@/lib/server/session";

const SECRET = "k".repeat(40);
const CODE = "the-real-access-code-123";

function form(fields: Record<string, string>) {
  const f = new FormData();
  for (const [k, v] of Object.entries(fields)) f.set(k, v);
  return f;
}
function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

beforeEach(() => {
  jar.clear();
  vi.stubEnv("AGENTOPS_SESSION_SECRET", SECRET);
  vi.stubEnv("AGENTOPS_API_URL", "http://api.test");
});

async function signIn() {
  vi.stubGlobal("fetch", vi.fn(async () => json(200, { principal: "access:tester" })));
  expect(await signInAction({ error: null }, form({ code: CODE }))).toEqual({ error: null });
}

describe("signInAction", () => {
  it("verifies the code with /api/whoami and stores only a sealed, httpOnly, strict cookie", async () => {
    const fetchMock = vi.fn(async () => json(200, { principal: "access:tester" }));
    vi.stubGlobal("fetch", fetchMock);
    await signInAction({ error: null }, form({ code: CODE }));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/whoami");
    expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${CODE}`);
    const cookie = jar.get(SESSION_COOKIE)!;
    expect(cookie.value).not.toContain(CODE);
    expect(cookie.options).toMatchObject({ httpOnly: true, sameSite: "strict", path: "/" });
  });

  it("reports invalid codes, lockouts and an unreachable API without setting a cookie", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(401, { detail: "a valid access code is required" })));
    expect((await signInAction({ error: null }, form({ code: "wrong" }))).error).toMatch(/isn't valid/);
    vi.stubGlobal("fetch", vi.fn(async () => json(429, { detail: "too many failed authentication attempts" }, { "Retry-After": "600" })));
    expect((await signInAction({ error: null }, form({ code: "wrong" }))).error).toMatch(/Too many requests/);
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("down"); }));
    expect((await signInAction({ error: null }, form({ code: "x" }))).error).toMatch(/Can't reach/);
    expect(jar.has(SESSION_COOKIE)).toBe(false);
  });

  it("fails closed when the session secret is missing", async () => {
    vi.stubEnv("AGENTOPS_SESSION_SECRET", "");
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    expect((await signInAction({ error: null }, form({ code: CODE }))).error).toMatch(/AGENTOPS_SESSION_SECRET/);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("createWorkflowAction", () => {
  it("refuses without a session and never calls the API", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const state = await createWorkflowAction({ status: "idle" }, form({ mode: "simulated" }));
    expect(state).toMatchObject({ status: "error" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards an allowlisted body with the session's code as a Bearer header", async () => {
    await signIn();
    const fetchMock = vi.fn(async () => json(202, { run_id: "r-1", execution_mode: "simulated", status: "queued" }));
    vi.stubGlobal("fetch", fetchMock);
    const state = await createWorkflowAction({ status: "idle" },
      form({ mode: "simulated", scenario: "policy_block", goal: "ignored", decided_by: "mallory" }));
    expect(state).toEqual({ status: "created", run: { run_id: "r-1", execution_mode: "simulated", status: "queued" } });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/runs");
    expect(JSON.parse(init.body as string)).toEqual({ mode: "simulated", scenario: "policy_block" });
    expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${CODE}`);
  });

  it("surfaces the daily cap with Retry-After and clears an invalid session on 401", async () => {
    await signIn();
    vi.stubGlobal("fetch", vi.fn(async () => json(429, { detail: "daily live budget cap $5.00 reached" }, { "Retry-After": "30" })));
    const capped = await createWorkflowAction({ status: "idle" }, form({ mode: "live", goal: "Win back churners" }));
    expect(capped).toEqual({ status: "error", message: "daily live budget cap $5.00 reached", retryAfter: 30 });

    vi.stubGlobal("fetch", vi.fn(async () => json(401, { detail: "a valid access code is required" })));
    const expired = await createWorkflowAction({ status: "idle" }, form({ mode: "simulated" }));
    expect(expired).toMatchObject({ status: "error", message: expect.stringMatching(/Sign in again/) });
    expect(jar.has(SESSION_COOKIE)).toBe(false);
  });

  it("validates input before calling the API", async () => {
    await signIn();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    expect(await createWorkflowAction({ status: "idle" }, form({ mode: "live", goal: " " })))
      .toMatchObject({ status: "error" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("signOutAction removes the session", async () => {
    await signIn();
    await signOutAction();
    expect(jar.has(SESSION_COOKIE)).toBe(false);
  });
});
