import type { Stage, StageState } from "@/lib/timeline";

const STYLES: Record<StageState, { dot: string; label: string }> = {
  done: { dot: "bg-emerald-500 border-emerald-500", label: "Done" },
  running: { dot: "bg-blue-500 border-blue-500 motion-safe:animate-pulse", label: "In progress" },
  waiting: { dot: "bg-amber-400 border-amber-500", label: "Waiting" },
  blocked: { dot: "bg-orange-500 border-orange-500", label: "Blocked" },
  stopped: { dot: "bg-red-500 border-red-500", label: "Stopped" },
  not_reached: { dot: "bg-transparent border-border", label: "Not reached" },
  skipped: { dot: "bg-transparent border-border border-dashed", label: "Not reached" },
};

export function StageRail({ stages }: { stages: Stage[] }) {
  return (
    <nav aria-label="Workflow stages">
      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {stages.map((stage) => {
          const style = STYLES[stage.state] ?? STYLES.not_reached;
          const gate = stage.key === "approval";
          return (
            <li key={stage.key}
              className={`rounded-lg border px-3 py-2 ${gate ? "border-amber-500/50 bg-amber-500/5" : "border-border bg-surface"}`}>
              <div className="flex items-center gap-2">
                <span aria-hidden className={`size-2.5 shrink-0 rounded-full border-2 ${style.dot}`} />
                <span className="text-sm font-medium">{stage.label}</span>
              </div>
              <p className="mt-1 text-xs text-muted">
                <span className="sr-only">{style.label}: </span>
                {stage.note || style.label}
              </p>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
