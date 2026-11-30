// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { GET as getDetail } from "./[id]/route";
import { GET as getTimeline } from "./[id]/timeline/route";

const ID = "3027a204-559a-469b-85c1-623add83e73c";
const ctx = (id: string) => ({ params: Promise.resolve({ id }) }) as never;
const req = {} as never;

describe("run read routes", () => {
  it("reject non-UUID ids without calling the API (no path traversal)", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    for (const bad of ["../whoami", "..%2F..%2Fapi%2Fwhoami", "not-a-uuid", `${ID}/../../x`]) {
      expect((await getDetail(req, ctx(bad))).status).toBe(400);
      expect((await getTimeline(req, ctx(bad))).status).toBe(400);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forward valid ids to the matching API path without credentials", async () => {
    vi.stubEnv("AGENTOPS_API_URL", "http://api.test");
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: 1 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const res = await getTimeline(req, ctx(ID));
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`http://api.test/api/runs/${ID}/timeline`);
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("map upstream errors without forwarding upstream bodies", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "run not found" }), { status: 404 })));
    const notFound = await getDetail(req, ctx(ID));
    expect(notFound.status).toBe(404);
    expect(await notFound.json()).toEqual({ error: "not_found" });

    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("down"); }));
    const down = await getDetail(req, ctx(ID));
    expect(down.status).toBe(502);
    expect(await down.json()).toEqual({ error: "api_unreachable" });
  });
});
