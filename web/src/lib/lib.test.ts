import { describe, expect, it } from "vitest";

import { costQualifier, formatUsd, relativeTime, shortId } from "./format";
import { isActive, statusMeta } from "./status";
import { MAX_GOAL_CHARS, parseWorkflowForm } from "./workflow-form";

function form(fields: Record<string, string>) {
  const f = new FormData();
  for (const [k, v] of Object.entries(fields)) f.set(k, v);
  return f;
}

describe("format", () => {
  it("formats small and normal USD amounts", () => {
    expect(formatUsd(0)).toBe("$0.00");
    expect(formatUsd(0.0042)).toBe("$0.0042");
    expect(formatUsd(1.5)).toBe("$1.50");
  });

  it("never presents simulated or unknown-mode costs as billed", () => {
    expect(costQualifier("simulated")).toBe("synthetic");
    expect(costQualifier("unknown")).toBe("unverified");
    expect(costQualifier("live")).toBeNull();
  });

  it("renders relative time", () => {
    const now = new Date("2026-11-30T12:00:00Z");
    expect(relativeTime("2026-11-30T11:59:50Z", now)).toBe("just now");
    expect(relativeTime("2026-11-30T11:50:00Z", now)).toBe("10 min ago");
    expect(relativeTime("2026-11-30T09:00:00Z", now)).toBe("3 h ago");
    expect(relativeTime("2026-11-28T12:00:00Z", now)).toBe("2 d ago");
    expect(relativeTime("not a date", now)).toBe("—");
    expect(shortId("604948be-c5fc-4082")).toBe("604948be");
  });
});

describe("status", () => {
  it("maps known statuses and flags active ones", () => {
    expect(statusMeta("blocked").label).toBe("Blocked");
    expect(isActive("running")).toBe(true);
    expect(isActive("queued")).toBe(true);
    expect(isActive("awaiting_approval")).toBe(false);
  });

  it("renders unknown statuses as raw text instead of failing", () => {
    expect(statusMeta("paused_for_maintenance")).toMatchObject({ label: "paused_for_maintenance", tone: "neutral" });
    expect(isActive("paused_for_maintenance")).toBe(false);
  });
});

describe("parseWorkflowForm", () => {
  it("builds a simulated body with only mode and scenario", () => {
    const parsed = parseWorkflowForm(form({ mode: "simulated", scenario: "revise", goal: "ignored", extra: "x" }));
    expect(parsed).toEqual({ ok: true, body: { mode: "simulated", scenario: "revise" } });
  });

  it("defaults the simulated scenario and rejects unknown ones", () => {
    expect(parseWorkflowForm(form({ mode: "simulated" }))).toEqual({ ok: true, body: { mode: "simulated", scenario: "approve" } });
    expect(parseWorkflowForm(form({ mode: "simulated", scenario: "drop_tables" })).ok).toBe(false);
  });

  it("requires a trimmed, bounded goal for live runs", () => {
    expect(parseWorkflowForm(form({ mode: "live", goal: "  Win back churners  " })))
      .toEqual({ ok: true, body: { mode: "live", goal: "Win back churners" } });
    expect(parseWorkflowForm(form({ mode: "live", goal: "   " })).ok).toBe(false);
    expect(parseWorkflowForm(form({ mode: "live", goal: "x".repeat(MAX_GOAL_CHARS + 1) })).ok).toBe(false);
  });

  it("rejects a missing or unknown mode", () => {
    expect(parseWorkflowForm(form({})).ok).toBe(false);
    expect(parseWorkflowForm(form({ mode: "admin" })).ok).toBe(false);
  });
});
