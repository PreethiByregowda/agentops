import type { NextRequest } from "next/server";

import { getRun } from "@/lib/server/agentops";
import { isRunId } from "@/lib/run-id";
import { proxyRead } from "@/lib/server/read-route";

// Read-only, public run detail for the execution view's polling. No credentials are attached.
export async function GET(_req: NextRequest, ctx: RouteContext<"/api/runs/[id]">) {
  const { id } = await ctx.params;
  if (!isRunId(id)) return Response.json({ error: "invalid_run_id" }, { status: 400, headers: { "Cache-Control": "no-store" } });
  return proxyRead(await getRun(id));
}
