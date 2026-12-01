import { isRunId } from "@/lib/run-id";

export const MAX_NOTE_CHARS = 500;
const HASH = /^[0-9a-f]{64}$/;

type Parsed<T> = { ok: true; runId: string; body: T } | { ok: false; message: string };

/** Approve: the run id plus the hash of the content the reviewer saw (and an optional note). */
export function parseApprove(form: FormData): Parsed<{ expected_content_hash: string; note?: string }> {
  const runId = String(form.get("run_id") ?? "");
  if (!isRunId(runId)) return { ok: false, message: "Invalid workflow id." };
  const hash = String(form.get("expected_content_hash") ?? "");
  if (!HASH.test(hash)) return { ok: false, message: "Reload the page and review the content before approving." };
  const note = String(form.get("note") ?? "").trim();
  if (note.length > MAX_NOTE_CHARS) return { ok: false, message: `Notes are limited to ${MAX_NOTE_CHARS} characters.` };
  return { ok: true, runId, body: note ? { expected_content_hash: hash, note } : { expected_content_hash: hash } };
}

/** Reject: the run id plus a required reason (1-500 characters). */
export function parseReject(form: FormData): Parsed<{ reason: string }> {
  const runId = String(form.get("run_id") ?? "");
  if (!isRunId(runId)) return { ok: false, message: "Invalid workflow id." };
  const reason = String(form.get("reason") ?? "").trim();
  if (!reason) return { ok: false, message: "A reason is required to reject." };
  if (reason.length > MAX_NOTE_CHARS) return { ok: false, message: `Reasons are limited to ${MAX_NOTE_CHARS} characters.` };
  return { ok: true, runId, body: { reason } };
}

export function parseActivate(form: FormData): Parsed<null> {
  const runId = String(form.get("run_id") ?? "");
  return isRunId(runId) ? { ok: true, runId, body: null } : { ok: false, message: "Invalid workflow id." };
}
