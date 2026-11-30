import type { AgentOutput } from "@/lib/timeline";

/** An agent's actual submitted output: visually distinct from activity and model-call metadata. */
export function AgentOutputCard({ output }: { output: AgentOutput }) {
  return (
    <section aria-label="Agent output" className="mt-3 rounded-lg border-l-4 border-accent bg-accent/5 px-4 py-3">
      <p className="text-xs font-semibold uppercase tracking-wide text-accent">Output</p>
      <div className="mt-2 space-y-2 text-sm">{body(output)}</div>
    </section>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="text-xs text-muted">{label}</p>
      <div>{children}</div>
    </div>
  );
}

function body(output: AgentOutput) {
  switch (output.kind) {
    case "plan":
      return (
        <>
          <Field label="Objective">{output.plan.objective}</Field>
          <Field label="Audience brief">{output.plan.audience_brief}</Field>
          <Field label="Success metric">{output.plan.success_metric}</Field>
          <Field label="Channels">{output.plan.channels.join(", ")}</Field>
          {output.plan.constraints.length > 0 && (
            <Field label="Constraints">
              <ul className="list-inside list-disc">{output.plan.constraints.map((c) => <li key={c}>{c}</li>)}</ul>
            </Field>
          )}
        </>
      );
    case "audience":
      return (
        <>
          <Field label="Audience">
            <span className="font-mono">{output.audience.name}</span> · {output.audience.size.toLocaleString("en-US")} customers
          </Field>
          <Field label="Rationale">{output.audience.rationale}</Field>
          <Field label="Audience SQL">
            <pre className="mt-1 max-h-60 overflow-auto rounded-md bg-surface-muted p-3 font-mono text-xs whitespace-pre-wrap">{output.audience.sql}</pre>
          </Field>
        </>
      );
    case "campaign":
      return (
        <>
          <Field label="Subject">{output.campaign.subject}</Field>
          <Field label="Channel · send window">{output.campaign.channel} · {output.campaign.send_window}</Field>
          <Field label={`Variants (${output.campaign.variants.length})`}>
            <ul className="mt-1 space-y-2">
              {output.campaign.variants.map((v) => (
                <li key={v.name} className="rounded-md border border-border bg-surface px-3 py-2">
                  <span className="font-medium">{v.name}</span>
                  <p className="text-muted">{v.body}</p>
                </li>
              ))}
            </ul>
          </Field>
          <Field label="Rationale">{output.campaign.rationale}</Field>
        </>
      );
    case "review":
      return (
        <>
          <Field label="Decision"><span className="font-medium uppercase">{output.review.decision}</span></Field>
          <Field label="Summary">{output.review.summary}</Field>
          {output.review.issues.length > 0 && (
            <Field label="Issues">
              <ul className="list-inside list-disc">{output.review.issues.map((i) => <li key={i}>{i}</li>)}</ul>
            </Field>
          )}
        </>
      );
  }
}
