"use client";

import { useState } from "react";

import type { Activity, AgentSection, Section } from "@/lib/timeline";

import { AgentOutputCard } from "./AgentOutputCard";

/** Deterministic UTC clock text (identical on server and client renders). */
export function utcTime(iso: string | null): string {
  return iso ? `${iso.slice(11, 19)} UTC` : "—";
}

export function estimatedDuration(start: string | null, end: string | null): string | null {
  if (!start || !end) return null;
  const ms = Date.parse(end) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return null;
  return ms < 1000 ? `≈ ${ms} ms` : `≈ ${(ms / 1000).toFixed(1)} s`;
}

const AGENT_ACCENT: Record<string, string> = {
  planner: "border-l-sky-500",
  data: "border-l-emerald-500",
  campaign: "border-l-violet-500",
  reviewer: "border-l-amber-500",
};

const STATE_TEXT: Record<AgentSection["state"], string> = {
  completed: "Completed",
  running: "In progress",
  stopped: "Stopped before producing output",
  incomplete: "No output recorded",
};

export function TimelineView({ sections, simulated }: { sections: Section[]; simulated: boolean }) {
  return (
    <ol className="space-y-4" aria-label="Execution timeline">
      {sections.map((section) =>
        section.kind === "agent" ? (
          <li key={section.key}><AgentSectionCard section={section} simulated={simulated} /></li>
        ) : (
          <li key={section.key} className="px-1">
            <ul className="space-y-1">
              {section.activities.map((a) => <ActivityRow key={a.id} activity={a} subtle />)}
            </ul>
          </li>
        ),
      )}
    </ol>
  );
}

function AgentSectionCard({ section, simulated }: { section: AgentSection; simulated: boolean }) {
  const duration = estimatedDuration(section.estimatedStart, section.lastActivityAt);
  return (
    <section aria-label={section.title}
      className={`rounded-xl border border-border border-l-4 bg-surface p-4 shadow-sm ${AGENT_ACCENT[section.agent] ?? ""}`}>
      <header className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="font-semibold">{section.title}</h3>
        <p className="text-xs text-muted">
          {STATE_TEXT[section.state]}
          {section.estimatedStart && <> · started ~{utcTime(section.estimatedStart)}</>}
          {duration && section.state !== "running" && (
            <> · <span title="Estimated from recorded timestamps and model latency">{duration} (estimated)</span></>
          )}
        </p>
      </header>

      {section.inFlightSince && (
        <p role="status" className="mt-2 flex items-center gap-2 text-sm text-blue-700 dark:text-blue-300">
          <span aria-hidden className="size-2 rounded-full bg-blue-500 motion-safe:animate-pulse" />
          {simulated ? "Waiting for a scripted model reply" : "Waiting for a model response"} since {utcTime(section.inFlightSince)}
        </p>
      )}
      {section.activities.length === 0 && !section.inFlightSince && (
        <p className="mt-2 text-sm text-muted">No activity recorded for this step.</p>
      )}

      {section.activities.length > 0 && (
        <ul className="mt-3 space-y-1">
          {section.activities.map((a) => <ActivityRow key={a.id} activity={a} />)}
        </ul>
      )}
      {section.output && <AgentOutputCard output={section.output} />}
    </section>
  );
}

const DOT: Record<string, string> = {
  ok: "bg-emerald-500",
  info: "bg-slate-400",
  error: "bg-red-500",
  denied: "bg-orange-500",
};

export function ActivityRow({ activity, subtle = false }: { activity: Activity; subtle?: boolean }) {
  const [open, setOpen] = useState(false);
  const expandable = activity.details.length > 0;
  const model = activity.tone === "model";
  const detailsId = `details-${activity.id}`;
  return (
    <li className={model || subtle ? "text-muted" : ""}>
      <div className="flex items-start gap-3 py-1">
        <span aria-hidden className={`mt-1.5 size-2 shrink-0 rounded-full ${DOT[activity.status] ?? "bg-slate-400"}`} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className={`text-sm ${model ? "" : "font-medium text-text"}`}>{activity.title}</span>
            {activity.badge && (
              <span className="rounded bg-surface-muted px-1.5 font-mono text-[11px] text-muted">{activity.badge}</span>
            )}
            <span className="font-mono text-xs text-muted">{utcTime(activity.at)}</span>
          </div>
          {activity.text && <p className="break-words text-sm text-muted">{activity.text}</p>}
          {expandable && (
            <button type="button" aria-expanded={open} aria-controls={detailsId} onClick={() => setOpen((o) => !o)}
              className="mt-0.5 text-xs font-medium text-accent hover:underline">
              {open ? "Hide details" : "Show details"}
            </button>
          )}
          {expandable && open && (
            <dl id={detailsId} className="mt-2 grid gap-x-4 gap-y-1 rounded-md border border-border bg-surface-muted/60 p-3 text-xs sm:grid-cols-[max-content_1fr]">
              {activity.details.map((row) => (
                <div key={row.label} className="contents">
                  <dt className="text-muted">{row.label}</dt>
                  <dd className={`${row.mono ? "font-mono" : ""} ${row.block ? "whitespace-pre-wrap break-words" : "break-words"} text-text`}>
                    {row.value}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </div>
    </li>
  );
}
