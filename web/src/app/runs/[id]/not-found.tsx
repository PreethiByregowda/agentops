import Link from "next/link";

import { Notice } from "@/components/ui";

export default function RunNotFound() {
  return (
    <main className="mx-auto w-full max-w-xl flex-1 space-y-4 px-4 py-16">
      <Notice tone="warning" title="Workflow not found">
        There is no workflow with that id. It may have been typed incorrectly.
      </Notice>
      <Link href="/" className="text-sm text-accent hover:underline">← All workflows</Link>
    </main>
  );
}
