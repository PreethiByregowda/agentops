import type { ReactNode } from "react";

export function Card({ title, description, action, children, className = "" }: {
  title?: string; description?: ReactNode; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-xl border border-border bg-surface shadow-sm ${className}`}>
      {(title || action) && (
        <header className="flex items-start justify-between gap-4 border-b border-border px-5 py-4">
          <div>
            {title && <h2 className="text-sm font-semibold">{title}</h2>}
            {description && <p className="mt-0.5 text-sm text-muted">{description}</p>}
          </div>
          {action}
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

export function Notice({ tone, title, children, role = "status" }: {
  tone: "info" | "success" | "error" | "warning"; title: string; children?: ReactNode; role?: "status" | "alert";
}) {
  const styles = {
    info: "border-blue-500/30 bg-blue-500/5",
    success: "border-emerald-500/30 bg-emerald-500/5",
    warning: "border-amber-500/40 bg-amber-500/5",
    error: "border-red-500/40 bg-red-500/5",
  }[tone];
  return (
    <div role={role} className={`rounded-lg border px-4 py-3 text-sm ${styles}`}>
      <p className="font-medium">{title}</p>
      {children && <div className="mt-1 text-muted">{children}</div>}
    </div>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div aria-hidden className={`animate-pulse rounded-md bg-surface-muted ${className}`} />;
}

export function CardSkeleton({ title, rows = 3 }: { title: string; rows?: number }) {
  return (
    <Card title={title}>
      <div className="space-y-3" role="status" aria-label={`Loading ${title.toLowerCase()}`}>
        {Array.from({ length: rows }, (_, i) => (
          <Skeleton key={i} className="h-9 w-full" />
        ))}
      </div>
    </Card>
  );
}

export const buttonClass =
  "inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition-colors " +
  "disabled:cursor-not-allowed disabled:opacity-50";
export const primaryButton = `${buttonClass} bg-accent text-accent-contrast hover:opacity-90`;
export const secondaryButton = `${buttonClass} border border-border bg-surface hover:bg-surface-muted`;
