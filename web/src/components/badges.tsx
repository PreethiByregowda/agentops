import type { ExecutionMode } from "@/lib/api/types";
import { statusMeta, type Tone } from "@/lib/status";

const TONES: Record<Tone, string> = {
  neutral: "bg-slate-500/10 text-slate-700 ring-slate-500/20 dark:text-slate-300",
  info: "bg-blue-500/10 text-blue-700 ring-blue-500/25 dark:text-blue-300",
  warning: "bg-amber-500/10 text-amber-800 ring-amber-500/30 dark:text-amber-300",
  success: "bg-emerald-500/10 text-emerald-700 ring-emerald-500/25 dark:text-emerald-300",
  danger: "bg-red-500/10 text-red-700 ring-red-500/25 dark:text-red-300",
  governance: "bg-orange-500/10 text-orange-800 ring-orange-500/30 dark:text-orange-300",
};

const base = "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset whitespace-nowrap";

export function StatusBadge({ status }: { status: string }) {
  const meta = statusMeta(status);
  return (
    <span className={`${base} ${TONES[meta.tone]}`} title={meta.hint}>
      {meta.active && <span aria-hidden className="size-1.5 rounded-full bg-current motion-safe:animate-pulse" />}
      {meta.label}
    </span>
  );
}

const MODES: Record<ExecutionMode, { label: string; className: string; hint: string }> = {
  simulated: {
    label: "Simulated",
    className: "bg-violet-500/10 text-violet-700 ring-violet-500/25 dark:text-violet-300",
    hint: "Scripted model replies (fixtures) on the real platform. Not Claude output; costs are synthetic.",
  },
  live: {
    label: "Live",
    className: "bg-emerald-500/10 text-emerald-700 ring-emerald-500/25 dark:text-emerald-300",
    hint: "Executed against the real Claude API.",
  },
  unknown: {
    label: "Unknown mode",
    className: "bg-slate-500/10 text-slate-600 ring-slate-500/20 dark:text-slate-400",
    hint: "Created outside the API (e.g. the CLI); its execution mode was not recorded.",
  },
};

export function ModeBadge({ mode }: { mode: ExecutionMode }) {
  const meta = MODES[mode] ?? MODES.unknown;
  return (
    <span className={`${base} ${meta.className}`} title={meta.hint}>
      {meta.label}
    </span>
  );
}

export function modeHint(mode: ExecutionMode): string {
  return (MODES[mode] ?? MODES.unknown).hint;
}
