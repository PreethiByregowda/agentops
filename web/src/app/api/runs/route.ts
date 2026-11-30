import { listRuns } from "@/lib/server/agentops";

// Read-only, public data: the recent-workflows list the dashboard polls.
// Explicit endpoint (no generic proxy); no credentials are attached.
export async function GET() {
  const result = await listRuns();
  if (!result.ok) {
    const status = result.error.kind === "unreachable" ? 502 : result.error.status === 429 ? 429 : 502;
    return Response.json({ error: result.error.kind === "unreachable" ? "api_unreachable" : "api_error" },
      { status, headers: { "Cache-Control": "no-store" } });
  }
  return Response.json(result.data, { headers: { "Cache-Control": "no-store" } });
}
