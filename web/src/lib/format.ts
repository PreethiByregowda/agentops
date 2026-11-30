import type { ExecutionMode } from "@/lib/api/types";

export function formatUsd(value: number): string {
  if (value === 0) return "$0.00";
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

/** What a cost figure means depends on the run's mode; never present synthetic costs as billed. */
export function costQualifier(mode: ExecutionMode): string | null {
  if (mode === "simulated") return "synthetic";
  if (mode === "unknown") return "unverified";
  return null;
}

export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  const seconds = Math.round((now.getTime() - then.getTime()) / 1000);
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return `${days} d ago`;
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}
