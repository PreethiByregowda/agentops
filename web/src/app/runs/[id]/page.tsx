import Link from "next/link";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { RunExecutionView } from "@/components/run/RunExecutionView";
import { CardSkeleton, Notice, Skeleton } from "@/components/ui";
import { isRunId } from "@/lib/run-id";
import { activateRunAction, approveRunAction, rejectRunAction } from "@/app/run-actions";
import { getRun, getTimeline } from "@/lib/server/agentops";
import { getSession } from "@/lib/server/session";

export const metadata = { title: "Workflow execution · AgentOps" };

export default function RunPage({ params }: PageProps<"/runs/[id]">) {
  return (
    <main className="mx-auto w-full max-w-6xl flex-1 space-y-6 px-4 py-8 sm:px-6">
      <Link href="/" className="text-sm text-accent hover:underline">← All workflows</Link>
      {/* Params are request-time data under Cache Components: resolve them inside Suspense. */}
      <Suspense fallback={<RunSkeleton />}>
        <RunLoader params={params} />
      </Suspense>
    </main>
  );
}

async function RunLoader({ params }: { params: PageProps<"/runs/[id]">["params"] }) {
  const { id } = await params;
  if (!isRunId(id)) notFound();
  const [detail, timeline, session] = await Promise.all([getRun(id), getTimeline(id), getSession()]);
  if (!detail.ok && detail.error.kind === "http" && detail.error.status === 404) notFound();
  if (!detail.ok || !timeline.ok) {
    const failure = !detail.ok ? detail.error : !timeline.ok ? timeline.error : null;
    return (
      <Notice tone="error" role="alert" title="This workflow couldn't be loaded">
        {failure?.kind === "unreachable"
          ? "Can't reach the AgentOps API. Check that it is running, then reload."
          : "The AgentOps API returned an error. Reload to try again."}
      </Notice>
    );
  }
  // Only the principal (never the access code) reaches the client; the actions re-check the session.
  return (
    <RunExecutionView initialDetail={detail.data} initialTimeline={timeline.data}
      principal={session?.principal ?? null}
      actions={session ? { approve: approveRunAction, reject: rejectRunAction, activate: activateRunAction } : null} />
  );
}

function RunSkeleton() {
  return (
    <div className="space-y-6" role="status" aria-label="Loading workflow">
      <Skeleton className="h-8 w-2/3" />
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {Array.from({ length: 7 }, (_, i) => <Skeleton key={i} className="h-14" />)}
      </div>
      <CardSkeleton title="Execution timeline" rows={6} />
    </div>
  );
}
