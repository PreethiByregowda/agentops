"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { RunDetail, Timeline } from "@/lib/api/types";
import { buildTimeline, isRunActive } from "@/lib/timeline";

import { ModeBadge, StatusBadge } from "../badges";
import { Card, Notice } from "../ui";
import { GovernancePanel, type GovernanceActions } from "./GovernancePanel";
import { StageRail } from "./StageRail";
import { TimelineView, utcTime } from "./TimelineView";

const ACTIVE_POLL_MS = 2000;
const ERROR_BACKOFF_MS = 8000;

type Fetcher = (url: string) => Promise<Response>;
const defaultFetcher: Fetcher = (url) => fetch(url, { cache: "no-store" });

type Props = {
  initialDetail: RunDetail;
  initialTimeline: Timeline;
  fetcher?: Fetcher;
  principal?: string | null;            // signed-in principal, display only
  actions?: GovernanceActions | null;   // decision/activation Server Actions (null when signed out)
};

/**
 * One workflow's execution. Polls detail + timeline (via the Next.js server) while the run is
 * queued/running/executing or has a model call in flight; stops at any other status.
 */
export function RunExecutionView({ initialDetail, initialTimeline, fetcher = defaultFetcher, principal = null, actions = null }: Props) {
  const [detail, setDetail] = useState(initialDetail);
  const [timeline, setTimeline] = useState(initialTimeline);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const active = isRunActive(detail, timeline);
  const built = useMemo(() => buildTimeline(detail, timeline), [detail, timeline]);
  const runId = detail.run_id;

  // After a decision or activation: show the run the API returned, then refresh the timeline once
  // so the new audit events appear (a terminal run is not polled).
  const onRunUpdated = useCallback((run: RunDetail) => {
    setDetail(run);
    void fetcher(`/api/runs/${run.run_id}/timeline`)
      .then(async (r) => { if (r.ok) setTimeline((await r.json()) as Timeline); })
      .catch(() => undefined);
  }, [fetcher]);

  useEffect(() => {
    if (!active && !error) return;
    const timer = setTimeout(async () => {
      if (inFlight.current) return;
      inFlight.current = true;
      try {
        const [d, t] = await Promise.all([fetcher(`/api/runs/${runId}`), fetcher(`/api/runs/${runId}/timeline`)]);
        if (!d.ok || !t.ok) throw new Error(String(d.ok ? t.status : d.status));
        setDetail((await d.json()) as RunDetail);
        setTimeline((await t.json()) as Timeline);
        setError(null);
      } catch (e) {
        setError(e instanceof Error && e.message === "429"
          ? "The API is rate-limiting requests. Retrying shortly; showing the last loaded state."
          : "Lost contact with the AgentOps API. Retrying; showing the last loaded state.");
      } finally {
        inFlight.current = false;
      }
    }, error ? ERROR_BACKOFF_MS : ACTIVE_POLL_MS);
    return () => clearTimeout(timer);
  }, [active, error, detail, timeline, fetcher, runId]);

  const simulated = detail.execution_mode === "simulated";
  return (
    <div className="space-y-6">
      <header className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={detail.status} />
          <ModeBadge mode={detail.execution_mode} />
          {active && <span className="text-xs text-muted" role="status">Live updates on</span>}
        </div>
        <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{detail.goal}</h1>
        <p className="font-mono text-xs text-muted">
          {detail.run_id} · created {utcTime(detail.created_at)} {detail.created_at.slice(0, 10)}
          {detail.created_by ? ` by ${detail.created_by}` : ""}
        </p>
        {simulated && (
          <Notice tone="info" title="Simulated execution">
            Agent replies come from a scripted model{detail.scenario ? ` (scenario: ${detail.scenario})` : ""}: they are fixtures,
            not Claude output, and costs are synthetic. Everything else (guardrails, validation, policy gate, approvals) ran for real.
          </Notice>
        )}
        {detail.execution_mode === "unknown" && (
          <Notice tone="warning" title="Execution mode not recorded">
            This run was created outside the API (e.g. the CLI), so whether a real model was used isn&apos;t recorded.
          </Notice>
        )}
        {detail.error && (
          <Notice tone={detail.status === "blocked" ? "warning" : "error"} role="alert"
            title={detail.status === "blocked" ? "Stopped by governance" : "Execution error"}>
            {detail.error}
          </Notice>
        )}
        {error && <Notice tone="warning" title="Reconnecting">{error}</Notice>}
      </header>

      <StageRail stages={built.stages} />

      <GovernancePanel detail={detail} principal={principal} actions={actions} onRunUpdated={onRunUpdated} />

      <Card title="Execution timeline"
        description={active ? "Updating as the agents work." : "Recorded activity, oldest first. Times are UTC."}>
        {built.sections.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border px-6 py-8 text-center">
            <p className="font-medium">{active ? "Waiting for the first recorded activity" : "No recorded activity"}</p>
            <p className="mt-1 text-sm text-muted">
              {active ? "Agent activity appears here as soon as it is recorded."
                : "Nothing was recorded for this run, so there is nothing to show. Missing history is never reconstructed."}
            </p>
          </div>
        ) : (
          <>
            {!built.hasRecordedEvents && (
              <p className="mb-4 text-sm text-muted">
                Platform events (e.g. created, verdicts) weren&apos;t recorded for this run; showing model and tool activity only.
              </p>
            )}
            <TimelineView sections={built.sections} simulated={simulated} />
          </>
        )}
      </Card>
    </div>
  );
}
