/**
 * Display metadata for run statuses. The API types `status` as a free string, so unknown
 * values must render safely (raw text, neutral style) rather than break the UI.
 */
export type Tone = "neutral" | "info" | "warning" | "success" | "danger" | "governance";

const KNOWN: Record<string, { label: string; tone: Tone; active?: boolean; hint: string }> = {
  queued: { label: "Queued", tone: "neutral", active: true, hint: "Waiting for an execution slot" },
  running: { label: "Running", tone: "info", active: true, hint: "Agents are executing" },
  awaiting_approval: { label: "Awaiting approval", tone: "warning", hint: "Passed review; needs a human decision" },
  approved: { label: "Approved", tone: "info", hint: "Approved by a human; not yet activated" },
  activated: { label: "Activated", tone: "success", hint: "Audience synced to the destination" },
  rejected: { label: "Rejected", tone: "neutral", hint: "A human rejected activation" },
  blocked: { label: "Blocked", tone: "governance", hint: "Stopped by the reviewer or the policy gate" },
  failed: { label: "Failed", tone: "danger", hint: "Execution failed; may be resumable" },
};

export function statusMeta(status: string) {
  return KNOWN[status] ?? { label: status || "unknown", tone: "neutral" as Tone, active: false, hint: "Unrecognised status" };
}

export function isActive(status: string): boolean {
  return Boolean(KNOWN[status]?.active);
}
