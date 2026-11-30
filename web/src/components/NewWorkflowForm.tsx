"use client";

import { startTransition, useActionState, useEffect, useState, type FormEvent } from "react";

import type { CreateWorkflowState } from "@/app/actions";
import type { PublicConfig, Scenario } from "@/lib/api/types";
import { formatUsd, shortId } from "@/lib/format";
import { MAX_GOAL_CHARS } from "@/lib/workflow-form";

import { WORKFLOW_CREATED_EVENT } from "./RunsPanel";
import { ModeBadge } from "./badges";
import { Notice, primaryButton } from "./ui";

type Props = {
  config: PublicConfig;
  action: (prev: CreateWorkflowState, form: FormData) => Promise<CreateWorkflowState>;
};

const SCENARIO_LABELS: Record<Scenario, string> = {
  approve: "Approved path",
  policy_block: "Governance block",
  revise: "Revision loop",
};

export function NewWorkflowForm({ config, action }: Props) {
  const [state, dispatch, pending] = useActionState(action, { status: "idle" } as CreateWorkflowState);
  const [mode, setMode] = useState<"simulated" | "live">("simulated");
  const [goal, setGoal] = useState("");
  const [scenario, setScenario] = useState<Scenario>("approve");
  const liveAllowed = config.live_enabled;
  const capRemaining = config.daily_live_cap_usd - config.daily_live_allocated_usd;

  useEffect(() => {
    if (state.status === "created") window.dispatchEvent(new Event(WORKFLOW_CREATED_EVENT));
  }, [state]);

  const scenarios = Object.entries(config.scenarios) as [Scenario, string][];

  // Submitted via onSubmit rather than <form action>: React 19 resets a form's inputs after an
  // action-prop submission, which would discard the user's mode, scenario and objective (even on
  // error). Dispatching in a transition keeps them; the Server Action and its origin check are unchanged.
  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    startTransition(() => dispatch(form));
  }

  return (
    <form onSubmit={onSubmit} className="space-y-5">
      <fieldset>
        <legend className="text-sm font-medium">Execution mode</legend>
        <div className="mt-2 grid grid-cols-2 gap-2" role="radiogroup">
          <ModeOption value="simulated" checked={mode === "simulated"} onChange={setMode} title="Simulated"
            description="Real platform, scripted model replies. No API cost." />
          <ModeOption value="live" checked={mode === "live"} onChange={setMode} title="Live"
            description={liveAllowed ? `Real Claude. ${formatUsd(config.run_budget_usd)} budget per run.` : "Disabled on this server."}
            disabled={!liveAllowed} />
        </div>
      </fieldset>

      <div>
        <label htmlFor="goal" className="block text-sm font-medium">Business objective</label>
        {mode === "simulated" ? (
          <>
            <textarea id="goal" readOnly value={config.demo_goal} rows={2} aria-describedby="goal-help"
              className="mt-1 w-full resize-none rounded-lg border border-border bg-surface-muted px-3 py-2 text-sm text-muted" />
            <p id="goal-help" className="mt-1 text-xs text-muted">
              Simulated runs use this fixed demo objective: their model replies are scripted fixtures, so they can&apos;t
              respond to custom text.
            </p>
          </>
        ) : (
          <>
            <textarea id="goal" name="goal" required maxLength={MAX_GOAL_CHARS} rows={3} value={goal}
              onChange={(e) => setGoal(e.target.value)} placeholder={config.demo_goal} aria-describedby="goal-help"
              className="mt-1 w-full rounded-lg border border-border bg-surface px-3 py-2 text-sm" />
            <p id="goal-help" className="mt-1 flex justify-between text-xs text-muted">
              <span>Sent to the Planner agent. {formatUsd(Math.max(capRemaining, 0))} of today&apos;s live cap left.</span>
              <span className="tabular-nums">{goal.length}/{MAX_GOAL_CHARS}</span>
            </p>
          </>
        )}
      </div>

      {mode === "simulated" && (
        <fieldset>
          <legend className="text-sm font-medium">Scenario</legend>
          <div className="mt-2 space-y-2">
            {scenarios.map(([key, description]) => (
              <label key={key} className="flex cursor-pointer gap-3 rounded-lg border border-border px-3 py-2 has-[:checked]:border-accent has-[:checked]:bg-accent/5">
                <input type="radio" name="scenario" value={key} checked={scenario === key}
                  onChange={() => setScenario(key)} className="mt-1" />
                <span className="text-sm">
                  <span className="font-medium">{SCENARIO_LABELS[key] ?? key}</span>
                  <span className="block text-muted">{description}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
      )}
      <input type="hidden" name="mode" value={mode} />

      {state.status === "error" && (
        <Notice tone="error" role="alert" title="Workflow not created">
          {state.message}
          {state.retryAfter ? ` Retry in about ${state.retryAfter}s.` : null}
        </Notice>
      )}
      {state.status === "created" && (
        <Notice tone="success" title="Workflow created">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono">{shortId(state.run.run_id)}</span>
            <ModeBadge mode={state.run.execution_mode} />
            <span>status: {state.run.status}</span>
          </span>
          {state.run.execution_mode === "simulated" && (
            <span className="mt-1 block">Agents are running on the scripted model. Outputs are fixtures, not Claude responses.</span>
          )}
        </Notice>
      )}

      <button type="submit" className={`${primaryButton} w-full`} disabled={pending}>
        {pending ? "Creating…" : mode === "simulated" ? "Run simulated workflow" : "Run live workflow"}
      </button>
    </form>
  );
}

function ModeOption({ value, checked, onChange, title, description, disabled = false }: {
  value: "simulated" | "live"; checked: boolean; onChange: (v: "simulated" | "live") => void;
  title: string; description: string; disabled?: boolean;
}) {
  return (
    <label className={`flex flex-col rounded-lg border px-3 py-2 text-sm ${checked ? "border-accent bg-accent/5" : "border-border"} ${disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer"}`}>
      <span className="flex items-center gap-2 font-medium">
        <input type="radio" name="mode-choice" value={value} checked={checked} disabled={disabled}
          onChange={() => onChange(value)} />
        {title}
      </span>
      <span className="mt-0.5 text-xs text-muted">{description}</span>
    </label>
  );
}
