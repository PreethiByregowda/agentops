"use client";

import { useActionState } from "react";

import type { SignInState } from "@/app/actions";

import { Notice, primaryButton } from "./ui";

type Props = {
  action: (prev: SignInState, form: FormData) => Promise<SignInState>;
  disabledReason?: string | null;
};

export function SignInForm({ action, disabledReason = null }: Props) {
  const [state, formAction, pending] = useActionState(action, { error: null });

  if (disabledReason) {
    return <Notice tone="warning" title="Sign-in unavailable">{disabledReason}</Notice>;
  }
  return (
    <form action={formAction} className="space-y-3">
      <p className="text-sm text-muted">
        Browsing workflows is public. Creating workflows requires an access code. The code is kept
        on the server in an encrypted, HTTP-only cookie and is never readable by this page&apos;s scripts.
      </p>
      <div>
        <label htmlFor="access-code" className="block text-sm font-medium">Access code</label>
        <input
          id="access-code"
          name="code"
          type="password"
          autoComplete="off"
          required
          maxLength={256}
          className="mt-1 w-full rounded-lg border border-border bg-surface px-3 py-2 text-sm"
        />
      </div>
      {state.error && <Notice tone="error" role="alert" title="Couldn't sign in">{state.error}</Notice>}
      <button type="submit" className={primaryButton} disabled={pending}>
        {pending ? "Checking…" : "Sign in"}
      </button>
    </form>
  );
}
