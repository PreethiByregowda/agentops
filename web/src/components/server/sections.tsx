import "server-only";

import { createWorkflowAction, signInAction, signOutAction } from "@/app/actions";
import { NewWorkflowForm } from "@/components/NewWorkflowForm";
import { RunsPanel } from "@/components/RunsPanel";
import { SignInForm } from "@/components/SignInForm";
import { Card, Notice, secondaryButton } from "@/components/ui";
import { getConfig, listRuns } from "@/lib/server/agentops";
import { MIN_SECRET_LENGTH, sessionSecret } from "@/lib/server/env";
import { getSession } from "@/lib/server/session";
import { formatUsd } from "@/lib/format";

const UNREACHABLE = "Can't reach the AgentOps API. Start it with `python -m agentops.api` and reload.";

/** Header session indicator. Shows the principal only, never the code. */
export async function SessionIndicator() {
  const session = await getSession();
  if (!session) return <span className="text-sm text-muted">Public, read-only</span>;
  return (
    <form action={signOutAction} className="flex items-center gap-3">
      <span className="text-sm">Signed in as <span className="font-mono">{session.principal}</span></span>
      <button type="submit" className={`${secondaryButton} px-3 py-1.5`}>Sign out</button>
    </form>
  );
}

export async function WorkflowComposer() {
  const [config, session] = await Promise.all([getConfig(), getSession()]);
  return (
    <Card title="New workflow" description="Give the agents a business objective. The platform governs everything they do with it.">
      {!config.ok ? (
        <Notice tone="error" role="alert" title="Workflow creation unavailable">
          {config.error.kind === "unreachable" ? UNREACHABLE : config.error.message}
        </Notice>
      ) : !config.data.auth_configured ? (
        <Notice tone="warning" title="Creation is disabled on this API">
          No access codes are configured on the AgentOps API, so all changes are refused. Browsing still works.
        </Notice>
      ) : !session ? (
        <SignInForm
          action={signInAction}
          disabledReason={sessionSecret() ? null
            : `Set AGENTOPS_SESSION_SECRET (at least ${MIN_SECRET_LENGTH} characters) on the web server to enable sign-in.`}
        />
      ) : (
        <NewWorkflowForm config={config.data} action={createWorkflowAction} />
      )}
    </Card>
  );
}

export async function PlatformStatus() {
  const config = await getConfig();
  if (!config.ok) {
    return (
      <Card title="Platform">
        <Notice tone="error" role="alert" title="API unavailable">
          {config.error.kind === "unreachable" ? UNREACHABLE : config.error.message}
        </Notice>
      </Card>
    );
  }
  const c = config.data;
  const used = c.daily_live_cap_usd > 0 ? Math.min(c.daily_live_allocated_usd / c.daily_live_cap_usd, 1) : 0;
  return (
    <Card title="Platform">
      <dl className="space-y-4 text-sm">
        <Row label="API">
          <span className="inline-flex items-center gap-2"><span aria-hidden className="size-2 rounded-full bg-emerald-500" />Connected</span>
        </Row>
        <Row label="Live execution">
          {c.live_enabled ? "Enabled (real Claude API, real spend)" : "Disabled: simulated runs only"}
        </Row>
        <Row label="Per-run budget">{formatUsd(c.run_budget_usd)}</Row>
        <div>
          <Row label="Daily live cap">
            {formatUsd(c.daily_live_allocated_usd)} of {formatUsd(c.daily_live_cap_usd)} allocated
          </Row>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-muted" role="meter"
            aria-label="Daily live budget allocated" aria-valuemin={0} aria-valuemax={c.daily_live_cap_usd}
            aria-valuenow={c.daily_live_allocated_usd}>
            <div className="h-full rounded-full bg-accent" style={{ width: `${used * 100}%` }} />
          </div>
        </div>
      </dl>
      <p className="mt-5 border-t border-border pt-4 text-xs text-muted">
        Every run passes a deterministic policy gate and needs human approval before any audience is synced.
        Simulated runs exercise this whole path with scripted model replies.
      </p>
    </Card>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="text-muted">{label}</dt>
      <dd className="text-right font-medium">{children}</dd>
    </div>
  );
}

export async function RecentWorkflows() {
  const runs = await listRuns();
  return runs.ok
    ? <RunsPanel initialRuns={runs.data} initialError={null} />
    : <RunsPanel initialRuns={null} initialError={runs.error.kind === "unreachable" ? UNREACHABLE : runs.error.message} />;
}
