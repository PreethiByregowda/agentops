"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import type { RunSummary } from "@/lib/api/types";
import { isActive } from "@/lib/status";

import { RunsTable } from "./RunsTable";
import { Card, Notice, secondaryButton } from "./ui";

export const WORKFLOW_CREATED_EVENT = "agentops:workflow-created";
const ACTIVE_POLL_MS = 3000;
const ERROR_BACKOFF_MS = 10_000;

type Props = {
  initialRuns: RunSummary[] | null;
  initialError: string | null;
  fetchRuns?: () => Promise<Response>;
};

const defaultFetch = () => fetch("/api/runs", { cache: "no-store" });

// Wall clock for relative times, bucketed to 30s. Null on the server and during hydration,
// so the first client render matches the server HTML.
const CLOCK_MS = 30_000;
const subscribeClock = (onChange: () => void) => {
  const id = setInterval(onChange, CLOCK_MS);
  return () => clearInterval(id);
};
const clockSnapshot = () => Math.floor(Date.now() / CLOCK_MS) * CLOCK_MS;
const serverClockSnapshot = () => null;

/**
 * Recent workflows from GET /api/runs (via the Next.js server). Polls only while a run is
 * queued/running (or after a create, or after an error), so an idle dashboard is quiet.
 */
export function RunsPanel({ initialRuns, initialError, fetchRuns = defaultFetch }: Props) {
  const [runs, setRuns] = useState<RunSummary[] | null>(initialRuns);
  const [error, setError] = useState<string | null>(initialError);
  const [refreshing, setRefreshing] = useState(false);
  const [wake, setWake] = useState(0); // bumped by a create event to start polling immediately
  const inFlight = useRef(false);
  const clock = useSyncExternalStore(subscribeClock, clockSnapshot, serverClockSnapshot);
  const now = clock === null ? null : new Date(clock);

  const refresh = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRefreshing(true);
    try {
      const res = await fetchRuns();
      if (!res.ok) throw new Error(res.status === 429 ? "rate_limited" : "unavailable");
      setRuns((await res.json()) as RunSummary[]);
      setError(null);
    } catch (e) {
      setError(e instanceof Error && e.message === "rate_limited"
        ? "The API is rate-limiting requests. Retrying shortly."
        : "Can't reach the AgentOps API. Retrying shortly.");
    } finally {
      inFlight.current = false;
      setRefreshing(false);
    }
  }, [fetchRuns]);

  useEffect(() => {
    const onCreated = () => {
      void refresh();
      setWake((w) => w + 1);
    };
    window.addEventListener(WORKFLOW_CREATED_EVENT, onCreated);
    return () => window.removeEventListener(WORKFLOW_CREATED_EVENT, onCreated);
  }, [refresh]);

  const hasActive = runs?.some((r) => isActive(r.status)) ?? false;
  useEffect(() => {
    if (!hasActive && !error) return;
    const timer = setTimeout(() => void refresh(), error ? ERROR_BACKOFF_MS : ACTIVE_POLL_MS);
    return () => clearTimeout(timer);
  }, [hasActive, error, runs, wake, refresh]);

  return (
    <Card
      title="Recent workflows"
      description={hasActive ? "Updating while workflows are running…" : "The 50 most recent runs, newest first."}
      action={
        <button type="button" className={secondaryButton} onClick={() => void refresh()} disabled={refreshing}>
          {refreshing ? "Refreshing…" : "Refresh"}
        </button>
      }
    >
      {runs === null ? (
        <Notice tone="error" role="alert" title="Workflows couldn't be loaded">
          {error ?? "Unknown error."}
        </Notice>
      ) : runs.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border px-6 py-10 text-center">
          <p className="font-medium">No workflows yet</p>
          <p className="mt-1 text-sm text-muted">Create one above. It will appear here as soon as the API accepts it.</p>
        </div>
      ) : (
        <div className="space-y-3">
          {error && <Notice tone="warning" title="Showing the last loaded data">{error}</Notice>}
          <RunsTable runs={runs} now={now} />
        </div>
      )}
    </Card>
  );
}
