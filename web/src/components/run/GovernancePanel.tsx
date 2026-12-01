"use client";

import Link from "next/link";
import { startTransition, useActionState, useEffect, useState, type FormEvent } from "react";

import type { DecisionActionState } from "@/app/run-actions";
import type { RunDetail } from "@/lib/api/types";
import { MAX_NOTE_CHARS } from "@/lib/decision-form";

import { Notice, primaryButton, secondaryButton } from "../ui";
import { utcTime } from "./TimelineView";

export type DecisionAction = (prev: DecisionActionState, form: FormData) => Promise<DecisionActionState>;
export type GovernanceActions = { approve: DecisionAction; reject: DecisionAction; activate: DecisionAction };

type Props = {
  detail: RunDetail;
  principal: string | null;          // signed-in principal (display only; the API decides who acted)
  actions: GovernanceActions | null; // null when signed out
  onRunUpdated: (run: RunDetail) => void;
};

const DESTINATION = "mock_crm";
const idle: DecisionActionState = { status: "idle" };

/** Submit via onSubmit so React's post-action form reset can't wipe a typed note or reason. */
function useDecision(action: DecisionAction | undefined, onRunUpdated: (run: RunDetail) => void) {
  const [state, dispatch, pending] = useActionState(action ?? (async () => idle), idle);
  useEffect(() => {
    if (state.status !== "idle" && state.run) onRunUpdated(state.run);
  }, [state, onRunUpdated]);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    startTransition(() => dispatch(form));
  };
  return { state, pending, submit };
}

export function GovernancePanel({ detail, principal, actions, onRunUpdated }: Props) {
  return (
    <section aria-label="Governance and activation" className="grid gap-4 lg:grid-cols-3">
      <PolicyReview detail={detail} />
      <Approval detail={detail} principal={principal} actions={actions} onRunUpdated={onRunUpdated} />
      <Activation detail={detail} principal={principal} actions={actions} onRunUpdated={onRunUpdated} />
    </section>
  );
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-border bg-surface p-4 shadow-sm">
      <h2 className="text-sm font-semibold">{title}</h2>
      <div className="mt-3 space-y-3 text-sm">{children}</div>
    </div>
  );
}

function Result({ state }: { state: DecisionActionState }) {
  if (state.status === "done") return <Notice tone="success" title={state.message} />;
  if (state.status === "error") {
    return (
      <Notice tone="error" role="alert" title="Not done">
        {state.message}
        {state.retryAfter ? ` Retry in about ${state.retryAfter}s.` : ""}
      </Notice>
    );
  }
  return null;
}

// --------------------------------------------------------------------------- policy review
function PolicyReview({ detail }: { detail: RunDetail }) {
  const policy = detail.policy;
  const lastReview = detail.reviews[detail.reviews.length - 1];
  const channel = detail.campaigns[detail.campaigns.length - 1]?.channel ?? null;
  if (!policy) {
    return (
      <Panel title="Policy review">
        <p className="text-muted">
          {["failed", "blocked"].includes(detail.status) ? "The run stopped before the policy gate ran."
            : "The deterministic policy gate runs after the reviewer agent finishes."}
        </p>
      </Panel>
    );
  }
  const n = (v: number) => v.toLocaleString("en-US");
  const rules: { label: string; ok: boolean | null; value: string }[] = [
    { label: "Marketing consent", ok: policy.members_without_marketing_opt_in === 0,
      value: `${n(policy.members_without_marketing_opt_in)} members without opt-in` },
    channel === "email"
      ? { label: "Unsubscribes excluded (email)", ok: policy.members_who_unsubscribed === 0,
          value: `${n(policy.members_who_unsubscribed)} unsubscribed members` }
      : { label: "Unsubscribes", ok: null, value: `${n(policy.members_who_unsubscribed)} (rule applies to email only)` },
    { label: "No contact details in copy", ok: !policy.pii_detected_in_copy,
      value: policy.pii_detected_in_copy ? "Contact details found" : "None found" },
  ];
  const blocked = policy.violations.length > 0;
  return (
    <Panel title="Policy review">
      <p className={blocked ? "font-medium text-orange-700 dark:text-orange-300" : "font-medium text-emerald-700 dark:text-emerald-300"}>
        {blocked ? "Blocked by the policy gate" : "Passed the policy gate"}
        <span className="font-normal text-muted"> · {n(policy.audience_size)} customers checked</span>
      </p>
      <ul className="space-y-1.5" aria-label="Policy rules">
        {rules.map((r) => (
          <li key={r.label} className="flex items-start justify-between gap-3">
            <span>
              <span aria-hidden className="mr-1.5">{r.ok === null ? "–" : r.ok ? "✓" : "✗"}</span>
              {r.label}
              <span className="sr-only">: {r.ok === null ? "not applicable" : r.ok ? "pass" : "fail"}</span>
            </span>
            <span className="text-right text-xs text-muted">{r.value}</span>
          </li>
        ))}
      </ul>
      {blocked && (
        <ul className="list-inside list-disc rounded-md bg-orange-500/5 p-2 text-orange-800 dark:text-orange-300" aria-label="Violations">
          {policy.violations.map((v) => <li key={v}>{v}</li>)}
        </ul>
      )}
      {lastReview && (
        <p className="text-xs text-muted">
          Reviewer agent: <span className="font-medium uppercase">{lastReview.decision}</span>. {lastReview.summary}
          {" "}The gate is deterministic and overrides the reviewer.
        </p>
      )}
    </Panel>
  );
}

// --------------------------------------------------------------------------- approval
const STATE_LABEL = { current: "In force", superseded: "Superseded", invalidated: "Invalidated: content changed" } as const;

function Approval({ detail, principal, actions, onRunUpdated }: Props) {
  const approve = useDecision(actions?.approve, onRunUpdated);
  const reject = useDecision(actions?.reject, onRunUpdated);
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("");
  const awaiting = detail.status === "awaiting_approval";
  const busy = approve.pending || reject.pending;

  return (
    <Panel title="Human approval">
      <p className="text-xs text-muted">Required before activation. Every decision is recorded with who made it and when.</p>
      {awaiting && !actions && (
        <Notice tone="info" title="Awaiting a human decision">
          <Link href="/" className="text-accent hover:underline">Sign in on the dashboard</Link> to approve or reject.
        </Notice>
      )}
      {awaiting && actions && detail.content_hash && (
        <div className="space-y-3">
          <p className="text-xs text-muted">
            You are deciding on the audience and campaign shown in the timeline below
            (content <span className="font-mono">{detail.content_hash.slice(0, 12)}</span>). If they change before you
            submit, the approval is refused.
          </p>
          <form onSubmit={approve.submit} className="space-y-2" aria-label="Approve">
            <input type="hidden" name="run_id" value={detail.run_id} />
            <input type="hidden" name="expected_content_hash" value={detail.content_hash} />
            <label htmlFor="approve-note" className="block text-xs font-medium">Note (optional)</label>
            <textarea id="approve-note" name="note" rows={2} maxLength={MAX_NOTE_CHARS} value={note}
              onChange={(e) => setNote(e.target.value)}
              className="w-full rounded-lg border border-border bg-surface px-3 py-2" />
            <button type="submit" className={`${primaryButton} w-full`} disabled={busy}>
              {approve.pending ? "Approving…" : `Approve as ${principal}`}
            </button>
          </form>
          <form onSubmit={reject.submit} className="space-y-2" aria-label="Reject">
            <input type="hidden" name="run_id" value={detail.run_id} />
            <label htmlFor="reject-reason" className="block text-xs font-medium">Reason for rejecting (required)</label>
            <textarea id="reject-reason" name="reason" rows={2} required maxLength={MAX_NOTE_CHARS} value={reason}
              onChange={(e) => setReason(e.target.value)}
              className="w-full rounded-lg border border-border bg-surface px-3 py-2" />
            <button type="submit" className={`${secondaryButton} w-full`} disabled={busy || !reason.trim()}>
              {reject.pending ? "Rejecting…" : "Reject"}
            </button>
          </form>
        </div>
      )}
      {!awaiting && detail.decisions.length === 0 && (
        <p className="text-muted">
          {["blocked", "failed"].includes(detail.status) ? "Not available: the run stopped before reaching approval."
            : "Not reached yet."}
        </p>
      )}
      <Result state={approve.state} />
      <Result state={reject.state} />
      {detail.decisions.length > 0 && (
        <ol className="space-y-2" aria-label="Decision history">
          {[...detail.decisions].reverse().map((d, i) => (
            <li key={`${d.decided_at}-${i}`} className="rounded-md border border-border px-3 py-2">
              <p className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-medium capitalize">{d.decision}</span>
                <span className="text-xs text-muted">by {d.decided_by} · {d.decided_at.slice(0, 10)} {utcTime(d.decided_at)}</span>
              </p>
              <p className="text-xs text-muted">
                {STATE_LABEL[d.state] ?? d.state} · content <span className="font-mono">{d.content_hash_prefix}</span>
              </p>
              {d.note && <p className="mt-1 break-words">{d.decision === "rejected" ? "Reason: " : "Note: "}{d.note}</p>}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

// --------------------------------------------------------------------------- activation
function Activation({ detail, principal, actions, onRunUpdated }: Props) {
  const activate = useDecision(actions?.activate, onRunUpdated);
  // The confirmation is open only while the action state is the one it was opened against, so any
  // result (success or error) closes it without an effect.
  const [openedFor, setOpenedFor] = useState<DecisionActionState | null>(null);
  const confirming = openedFor !== null && openedFor === activate.state;
  const approvedForThisContent = detail.status === "approved" && Boolean(detail.approval?.matches_current_content);
  const sync = detail.sync;
  const size = detail.audience?.size ?? null;

  return (
    <Panel title="Activation">
      <p className="text-xs text-muted">
        A separate, explicit step after approval. Destination: <span className="font-mono">{DESTINATION}</span>, a mock
        destination inside AgentOps&apos; own database. No external system is contacted.
      </p>

      {!sync && !approvedForThisContent && (
        <p className="text-muted">
          {detail.status === "rejected" ? "Not allowed: activation was rejected."
            : detail.status === "approved" ? "Not allowed: the approval no longer matches the current content."
            : ["blocked", "failed"].includes(detail.status) ? "Not available: the run stopped before approval."
            : "Locked until a human approves."}
        </p>
      )}

      {approvedForThisContent && !actions && (
        <Notice tone="info" title="Approved, ready to activate">
          <Link href="/" className="text-accent hover:underline">Sign in on the dashboard</Link> to activate.
        </Notice>
      )}

      {approvedForThisContent && actions && !confirming && (
        <button type="button" className={`${primaryButton} w-full`} onClick={() => setOpenedFor(activate.state)} disabled={activate.pending}>
          Activate…
        </button>
      )}
      {approvedForThisContent && actions && confirming && (
        <form onSubmit={activate.submit} aria-label="Confirm activation"
          className="space-y-2 rounded-lg border border-amber-500/50 bg-amber-500/5 p-3">
          <input type="hidden" name="run_id" value={detail.run_id} />
          <p className="font-medium">Confirm activation</p>
          <p>
            Sync <strong>{size === null ? "this audience" : `${size.toLocaleString("en-US")} customers`}</strong>
            {detail.audience ? <> (<span className="font-mono">{detail.audience.name}</span>)</> : null} to{" "}
            <span className="font-mono">{DESTINATION}</span>.
          </p>
          <p className="text-xs text-muted">
            {DESTINATION} is a mock destination stored in AgentOps&apos; own database. No external system will be contacted.
            Only differences from what {DESTINATION} already holds for this audience are applied, so the sync may
            add fewer than the full count; it records exactly how many were added, removed and unchanged. You are
            activating as {principal}.
          </p>
          <div className="flex gap-2">
            <button type="submit" className={primaryButton} disabled={activate.pending}>
              {activate.pending ? "Activating…" : "Confirm activation"}
            </button>
            <button type="button" className={secondaryButton} onClick={() => setOpenedFor(null)} disabled={activate.pending}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <Result state={activate.state} />

      {sync && (
        <section aria-label="Sync result">
        <dl className="grid grid-cols-3 gap-2 rounded-md border border-border p-3 text-center">
          <div><dt className="text-xs text-muted">Added</dt><dd className="text-lg font-semibold tabular-nums">{sync.added.toLocaleString("en-US")}</dd></div>
          <div><dt className="text-xs text-muted">Removed</dt><dd className="text-lg font-semibold tabular-nums">{sync.removed.toLocaleString("en-US")}</dd></div>
          <div><dt className="text-xs text-muted">Unchanged</dt><dd className="text-lg font-semibold tabular-nums">{sync.unchanged.toLocaleString("en-US")}</dd></div>
          <p className="col-span-3 text-xs text-muted">
            {sync.status} · <span className="font-mono">{sync.audience_name}</span> → <span className="font-mono">{sync.destination}</span>
            {" · "}{sync.activated_by ? `by ${sync.activated_by}` : "activator not recorded"} · {sync.synced_at.slice(0, 10)} {utcTime(sync.synced_at)}
          </p>
        </dl>
        </section>
      )}
      {detail.syncs.length > 1 && (
        <p className="text-xs text-muted">{detail.syncs.length} syncs recorded for this run; the latest is shown.</p>
      )}

      {detail.activation_attempts.length > 0 && (
        <ol className="space-y-1 text-xs" aria-label="Activation attempts">
          {[...detail.activation_attempts].reverse().map((a, i) => (
            <li key={`${a.attempted_at}-${i}`} className="flex flex-wrap gap-x-2">
              <span className={a.outcome === "succeeded" ? "text-emerald-700 dark:text-emerald-300"
                : a.outcome === "failed" ? "text-red-700 dark:text-red-300" : "text-orange-700 dark:text-orange-300"}>
                {a.outcome}
              </span>
              <span className="text-muted">{a.attempted_by ?? "actor not recorded"} · {utcTime(a.attempted_at)}</span>
              {a.reason && <span className="w-full break-words text-muted">{a.reason}</span>}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}
