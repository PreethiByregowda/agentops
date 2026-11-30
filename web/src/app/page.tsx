import { Suspense } from "react";

import { PlatformStatus, RecentWorkflows, WorkflowComposer } from "@/components/server/sections";
import { CardSkeleton } from "@/components/ui";

const PIPELINE = ["Planner", "Data agent", "Campaign agent", "Reviewer", "Policy gate", "Human approval", "Activation"];

export default function DashboardPage() {
  return (
    <main className="mx-auto w-full max-w-6xl flex-1 space-y-6 px-4 py-8 sm:px-6">
      <section>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Governed multi-agent workflows</h1>
        <p className="mt-2 max-w-3xl text-muted">
          Four AI agents turn a business objective into a customer audience and campaign. The platform enforces
          budgets, SQL and PII guardrails, a deterministic policy gate and human approval before anything is activated.
        </p>
        <ol className="mt-4 flex flex-wrap items-center gap-x-2 gap-y-2 text-xs" aria-label="Workflow stages">
          {PIPELINE.map((step, i) => (
            <li key={step} className="flex items-center gap-2">
              <span className="rounded-md border border-border bg-surface px-2 py-1">{step}</span>
              {i < PIPELINE.length - 1 && <span aria-hidden className="text-muted">→</span>}
            </li>
          ))}
        </ol>
      </section>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Suspense fallback={<CardSkeleton title="New workflow" rows={4} />}>
          <WorkflowComposer />
        </Suspense>
        <Suspense fallback={<CardSkeleton title="Platform" rows={4} />}>
          <PlatformStatus />
        </Suspense>
      </div>

      <Suspense fallback={<CardSkeleton title="Recent workflows" rows={5} />}>
        <RecentWorkflows />
      </Suspense>
    </main>
  );
}
