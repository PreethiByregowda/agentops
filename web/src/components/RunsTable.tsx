import Link from "next/link";

import type { RunSummary } from "@/lib/api/types";
import { costQualifier, formatUsd, relativeTime, shortId } from "@/lib/format";

import { ModeBadge, StatusBadge } from "./badges";

const STAGES: Record<string, string> = {
  plan: "Planner",
  audience: "Data agent",
  campaign: "Campaign agent",
  review: "Reviewer",
};

export function stageLabel(stage: string | null): string {
  if (!stage) return "—";
  const [base, revision] = stage.split(".");
  const label = STAGES[base] ?? stage;
  return revision ? `${label} (revision ${revision.replace("r", "")})` : label;
}

function Created({ iso, now }: { iso: string; now: Date | null }) {
  // Deterministic text on the server render; relative time only after mount (no hydration mismatch).
  const absolute = `${iso.slice(0, 16).replace("T", " ")} UTC`;
  return (
    <time dateTime={iso} title={absolute}>
      {now ? relativeTime(iso, now) : absolute}
    </time>
  );
}

export function RunsTable({ runs, now }: { runs: RunSummary[]; now: Date | null }) {
  return (
    <div className="-mx-5 overflow-x-auto">
      <table className="w-full text-left text-sm sm:min-w-[36rem]">
        <caption className="sr-only">Recent workflows, newest first</caption>
        <thead className="border-b border-border text-xs uppercase tracking-wide text-muted">
          <tr>
            <th scope="col" className="px-5 py-2 font-medium">Workflow</th>
            <th scope="col" className="hidden px-3 py-2 font-medium sm:table-cell">Mode</th>
            <th scope="col" className="px-3 py-2 font-medium">Status</th>
            <th scope="col" className="hidden px-3 py-2 font-medium md:table-cell">Last completed step</th>
            <th scope="col" className="hidden px-3 py-2 text-right font-medium sm:table-cell">Model cost</th>
            <th scope="col" className="hidden px-5 py-2 text-right font-medium sm:table-cell">Created</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {runs.map((run) => {
            const qualifier = costQualifier(run.execution_mode);
            return (
              <tr key={run.run_id} className="align-top">
                <td className="max-w-[22rem] px-5 py-3">
                  <Link href={`/runs/${run.run_id}`} className="line-clamp-2 font-medium hover:text-accent hover:underline" title={run.goal}>
                    {run.goal}
                  </Link>
                  <p className="mt-0.5 font-mono text-xs text-muted">{shortId(run.run_id)}</p>
                  <div className="mt-1.5 sm:hidden"><ModeBadge mode={run.execution_mode} /></div>
                </td>
                <td className="hidden px-3 py-3 sm:table-cell"><ModeBadge mode={run.execution_mode} /></td>
                <td className="px-3 py-3 pr-5 sm:pr-3"><StatusBadge status={run.status} /></td>
                <td className="hidden px-3 py-3 text-muted md:table-cell">{stageLabel(run.stage)}</td>
                <td className="hidden px-3 py-3 text-right tabular-nums sm:table-cell">
                  {formatUsd(run.billed_usd)}
                  {qualifier && <span className="block text-xs text-muted">{qualifier}</span>}
                </td>
                <td className="hidden whitespace-nowrap px-5 py-3 text-right text-muted sm:table-cell">
                  <Created iso={run.created_at} now={now} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
