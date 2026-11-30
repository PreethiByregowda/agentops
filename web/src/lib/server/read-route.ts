import "server-only";

import type { ApiResult } from "./agentops";

const NO_STORE = { "Cache-Control": "no-store" };

/** Map an API read result to a browser response. Never forwards upstream error bodies. */
export function proxyRead<T>(result: ApiResult<T>): Response {
  if (result.ok) return Response.json(result.data, { headers: NO_STORE });
  if (result.error.kind === "unreachable") return Response.json({ error: "api_unreachable" }, { status: 502, headers: NO_STORE });
  const status = result.error.status === 404 ? 404 : result.error.status === 429 ? 429 : 502;
  return Response.json({ error: status === 404 ? "not_found" : status === 429 ? "rate_limited" : "api_error" },
    { status, headers: NO_STORE });
}
