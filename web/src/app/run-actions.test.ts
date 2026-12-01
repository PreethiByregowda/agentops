// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";

const jar = new Map<string, { value: string }>();
vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => (jar.has(name) ? { name, value: jar.get(name)!.value } : undefined),
    set: (name: string, value: string) => jar.set(name, { value }),
    delete: (name: string) => jar.delete(name),
  }),
}));

import { SESSION_COOKIE, seal } from "@/lib/server/session";
import { parseApprove, parseReject } from "@/lib/decision-form";

import { activateRunAction, approveRunAction, rejectRunAction } from "./run-actions";

const SECRET = "k".repeat(40);
const CODE = "the-real-access-code-123";
const RUN = "3027a204-559a-469b-85c1-623add83e73c";
const HASH = "a".repeat(64);
const idle = { status: "idle" } as const;

function form(fields: Record<string, string>) {
  const f = new FormData();
  for (const [k, v] of Object.entries(fields)) f.set(k, v);
  return f;
}
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

beforeEach(() => {
  jar.clear();
  vi.stubEnv("AGENTOPS_SESSION_SECRET", SECRET);
  vi.stubEnv("AGENTOPS_API_URL", "http://api.test");
  jar.set(SESSION_COOKIE, { value: seal({ code: CODE, principal: "access:tester" }, SECRET) });
});

describe("decision form parsing", () => {
  it("requires a valid run id and the reviewed content hash for approval", () => {
    expect(parseApprove(form({ run_id: RUN, expected_content_hash: HASH }))).toEqual({ ok: true, runId: RUN, body: { expected_content_hash: HASH } });
    expect(parseApprove(form({ run_id: RUN, expected_content_hash: HASH, note: "  fine  " })).ok && true).toBe(true);
    expect(parseApprove(form({ run_id: "../x", expected_content_hash: HASH })).ok).toBe(false);
    expect(parseApprove(form({ run_id: RUN, expected_content_hash: "abc" })).ok).toBe(false);
    expect(parseApprove(form({ run_id: RUN, expected_content_hash: HASH, note: "x".repeat(501) })).ok).toBe(false);
  });

  it("requires a 1-500 character rejection reason", () => {
    expect(parseReject(form({ run_id: RUN, reason: "  Wrong audience  " }))).toEqual({ ok: true, runId: RUN, body: { reason: "Wrong audience" } });
    expect(parseReject(form({ run_id: RUN, reason: "   " })).ok).toBe(false);
    expect(parseReject(form({ run_id: RUN })).ok).toBe(false);
    expect(parseReject(form({ run_id: RUN, reason: "x".repeat(501) })).ok).toBe(false);
  });
});

describe("decision Server Actions", () => {
  it("approve sends only the allowlisted body with the session's code, never an identity", async () => {
    const fetchMock = vi.fn(async () => json(200, { run_id: RUN, status: "approved" }));
    vi.stubGlobal("fetch", fetchMock);
    const state = await approveRunAction(idle, form({
      run_id: RUN, expected_content_hash: HASH, note: "ok", decided_by: "mallory", principal: "access:mallory",
    }));
    expect(state).toMatchObject({ status: "done" });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`http://api.test/api/runs/${RUN}/approve`);
    expect(JSON.parse(init.body as string)).toEqual({ expected_content_hash: HASH, note: "ok" });
    expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${CODE}`);
  });

  it("reject sends the reason; activate sends no body", async () => {
    const fetchMock = vi.fn(async () => json(200, { run_id: RUN }));
    vi.stubGlobal("fetch", fetchMock);
    await rejectRunAction(idle, form({ run_id: RUN, reason: "Not this month" }));
    await activateRunAction(idle, form({ run_id: RUN, activated_by: "mallory" }));
    const [rejectCall, activateCall] = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(rejectCall[0]).toMatch(/\/reject$/);
    expect(JSON.parse(rejectCall[1].body as string)).toEqual({ reason: "Not this month" });
    expect(activateCall[0]).toMatch(/\/activate$/);
    expect(activateCall[1].body).toBeUndefined();
  });

  it("refuses without a session and never calls the API", async () => {
    jar.clear();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    for (const action of [approveRunAction, rejectRunAction, activateRunAction]) {
      expect(await action(idle, form({ run_id: RUN, expected_content_hash: HASH, reason: "x" }))).toMatchObject({ status: "error" });
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("on a conflict, reloads and returns the run's actual state", async () => {
    const fresh = { run_id: RUN, status: "activated" };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(json(409, { detail: "Run is activated; it must be approved before activation" }))
      .mockResolvedValueOnce(json(200, fresh));
    vi.stubGlobal("fetch", fetchMock);
    const state = await activateRunAction(idle, form({ run_id: RUN }));
    expect(state).toEqual({ status: "error", message: "Run is activated; it must be approved before activation", run: fresh, retryAfter: null });
    expect((fetchMock.mock.calls[1] as unknown as [string])[0]).toBe(`http://api.test/api/runs/${RUN}`);
  });

  it("clears an invalid session on 401 and surfaces a rolled-back activation failure", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(503, { detail: "Activation failed and was rolled back: nothing was synced. It is safe to retry." })));
    expect(await activateRunAction(idle, form({ run_id: RUN }))).toMatchObject({ status: "error", message: expect.stringMatching(/nothing was synced/) });
    vi.stubGlobal("fetch", vi.fn(async () => json(401, { detail: "a valid access code is required" })));
    expect(await approveRunAction(idle, form({ run_id: RUN, expected_content_hash: HASH }))).toMatchObject({ status: "error" });
    expect(jar.has(SESSION_COOKIE)).toBe(false);
  });
});
