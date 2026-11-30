"use client";

import { Notice, primaryButton } from "@/components/ui";

// Route-level error boundary for unexpected render errors. Never shows stack traces or details.
export default function Error({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <main className="mx-auto w-full max-w-xl flex-1 space-y-4 px-4 py-16">
      <Notice tone="error" role="alert" title="Something went wrong">
        The dashboard hit an unexpected error. Your workflows are unaffected.
      </Notice>
      <button type="button" className={primaryButton} onClick={reset}>Try again</button>
    </main>
  );
}
