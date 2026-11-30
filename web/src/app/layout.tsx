import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { Suspense } from "react";

import { SessionIndicator } from "@/components/server/sections";

import "./globals.css";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "AgentOps",
  description: "Multi-agent AI execution and governance platform",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="flex min-h-full flex-col font-sans">
        <header className="border-b border-border bg-surface">
          <div className="mx-auto flex w-full max-w-6xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
            <div className="flex items-center gap-2">
              <span aria-hidden className="grid size-7 place-items-center rounded-md bg-accent text-xs font-bold text-accent-contrast">A</span>
              <span className="font-semibold">AgentOps</span>
              <span className="hidden text-sm text-muted sm:inline">· execution &amp; governance</span>
            </div>
            <Suspense fallback={<span className="text-sm text-muted">…</span>}>
              <SessionIndicator />
            </Suspense>
          </div>
        </header>
        {children}
        <footer className="border-t border-border py-4 text-center text-xs text-muted">
          AgentOps portfolio demo · Simulated runs use a scripted model; live runs call Claude only when enabled on the server.
        </footer>
      </body>
    </html>
  );
}
