import { describe, expect, it } from "vitest";

import type { RunDetail, Timeline, TimelineItem } from "@/lib/api/types";
import activated from "@/test/recorded/approve-activated.json";
import cli from "@/test/recorded/cli-failed-no-events.json";
import revise from "@/test/recorded/revise-awaiting-approval.json";

import { buildTimeline, parseAgent, type AgentSection } from "./timeline";

const rec = (r: { detail: unknown; timeline: unknown }) => ({ detail: r.detail as RunDetail, timeline: r.timeline as Timeline });
const agents = (sections: ReturnType<typeof buildTimeline>["sections"]) =>
  sections.filter((s): s is AgentSection => s.kind === "agent");

function item(over: Partial<TimelineItem>): TimelineItem {
  return { id: `x:${Math.random()}`, at: "2026-11-30T10:00:00.000Z", type: "event", agent: "platform", summary: "", status: "info", ...over } as TimelineItem;
}

describe("parseAgent", () => {
  it("maps agent names and revision suffixes, and rejects non-agents", () => {
    expect(parseAgent("campaign.r1")).toEqual({ agent: "campaign", revision: 1 });
    expect(parseAgent("planner")).toEqual({ agent: "planner", revision: 0 });
    expect(parseAgent("platform")).toBeNull();
    expect(parseAgent("api")).toBeNull();
  });
});

describe("buildTimeline: recorded revision run", () => {
  const { detail, timeline } = rec(revise);
  const built = buildTimeline(detail, timeline);
  const sections = agents(built.sections);

  it("orders agent sections chronologically, including the revision round", () => {
    expect(sections.map((s) => `${s.agent}.${s.revision}`))
      .toEqual(["planner.0", "data.0", "campaign.0", "reviewer.0", "campaign.1", "reviewer.1"]);
    expect(sections.every((s) => s.state === "completed")).toBe(true);
  });

  it("drops only the orchestrator events that mirror tool calls", () => {
    const mirrors = timeline.items.filter((i) => i.type === "event" && i.kind === "tool").length;
    const shown = built.sections.reduce((n, s) => n + s.activities.length, 0);
    expect(mirrors).toBeGreaterThan(0);
    expect(shown).toBe(timeline.items.length - mirrors);
  });

  it("attaches each verdict to the review round that produced it", () => {
    const [first, second] = sections.filter((s) => s.agent === "reviewer");
    expect(first.activities.some((a) => a.title === "Reviewer verdict" && a.text?.startsWith("REVISE"))).toBe(true);
    expect(second.activities.some((a) => a.title === "Reviewer verdict" && a.text?.startsWith("APPROVE"))).toBe(true);
  });

  it("shows actual outputs per agent and round, from run detail only", () => {
    expect(sections[0].output?.kind).toBe("plan");
    expect(sections[1].output).toMatchObject({ kind: "audience", audience: { name: detail.audience!.name } });
    expect(sections[2].output).toMatchObject({ kind: "campaign", campaign: { revision: 0 } });
    expect(sections[4].output).toMatchObject({ kind: "campaign", campaign: { revision: 1 } });
    expect(sections[5].output).toMatchObject({ kind: "review", review: { decision: "approve" } });
  });

  it("labels simulated model calls as scripted, never as a Claude model", () => {
    const model = sections.flatMap((s) => s.activities).filter((a) => a.tone === "model");
    expect(model.length).toBeGreaterThan(0);
    expect(model.every((a) => a.title === "Scripted model reply")).toBe(true);
    const text = JSON.stringify(built);
    expect(text).not.toMatch(/claude/i);
    expect(model[0].details.find((d) => d.label === "Model")?.value).toBe("Scripted model (simulated)");
    expect(model[0].details.find((d) => d.label === "Cost")?.value).toMatch(/\(synthetic\)$/);
  });

  it("estimates section start from model latency (before the first completion time)", () => {
    const planner = sections[0];
    const firstCall = timeline.items.find((i) => i.type === "llm_call" && i.agent === "planner")!;
    expect(Date.parse(planner.estimatedStart!)).toBe(Date.parse(firstCall.at) - firstCall.latency_ms!);
  });

  it("keeps human approval as a pending, mandatory gate before activation", () => {
    const stage = Object.fromEntries(built.stages.map((s) => [s.key, s]));
    expect(["planner", "data", "campaign", "reviewer", "policy"].map((k) => stage[k].state)).toEqual(Array(5).fill("done"));
    expect(stage.approval).toMatchObject({ state: "waiting", note: "Required: awaiting a human decision" });
    expect(stage.activation).toMatchObject({ state: "not_reached", note: "Locked until a human approves" });
    expect(built.active).toBe(false);
  });
});

describe("buildTimeline: other recorded runs", () => {
  it("shows the human decision and sync for an activated run", () => {
    const { detail, timeline } = rec(activated);
    const stage = Object.fromEntries(buildTimeline(detail, timeline).stages.map((s) => [s.key, s]));
    expect(stage.approval.state).toBe("done");
    expect(stage.approval.note).toBe(`Approved by ${detail.approval!.decided_by}`);
    expect(stage.activation).toMatchObject({ state: "done" });
    expect(stage.activation.note).toContain(`+${detail.sync!.added.toLocaleString("en-US")}`);
  });

  it("reconstructs nothing for a run with no recorded history", () => {
    const { detail, timeline } = rec(cli);
    const built = buildTimeline(detail, timeline);
    expect(built.sections).toEqual([]);
    expect(built.hasRecordedEvents).toBe(false);
    expect(built.stages.slice(0, 4).every((s) => s.state === "not_reached")).toBe(true);
    expect(built.stages.find((s) => s.key === "approval")!.state).toBe("skipped");
  });
});

describe("buildTimeline: edge cases", () => {
  const base = rec(revise);
  const running: RunDetail = { ...base.detail, status: "running", executing: true, plan: base.detail.plan, audience: null,
    campaigns: [], reviews: [], policy: null };

  it("shows an in-flight call for an agent with no recorded activity yet, without inventing items", () => {
    const tl: Timeline = { ...base.timeline, items: base.timeline.items.filter((i) => i.agent === "planner" || i.agent === "api"),
      in_flight: [{ agent: "data", since: "2026-11-30T19:24:09.000Z" }] };
    const built = buildTimeline(running, tl);
    const data = agents(built.sections).find((s) => s.agent === "data")!;
    expect(data).toMatchObject({ state: "running", inFlightSince: "2026-11-30T19:24:09.000Z", activities: [] });
    expect(built.stages.find((s) => s.key === "data")!.state).toBe("running");
    expect(built.active).toBe(true);
  });

  it("renders unknown types, kinds and statuses generically with their raw label", () => {
    const tl: Timeline = { ...base.timeline, in_flight: [], items: [
      item({ type: "event", kind: "snapshot_taken", summary: "something new" }),
      item({ type: "telemetry" as TimelineItem["type"], summary: "future item", status: "weird" as TimelineItem["status"] }),
    ] };
    const acts = buildTimeline(base.detail, tl).sections.flatMap((s) => s.activities);
    expect(acts[0]).toMatchObject({ title: "Event", badge: "snapshot_taken", text: "something new" });
    expect(acts[1]).toMatchObject({ title: "Recorded activity", badge: "telemetry" });
  });

  it("marks an agent stopped when a failed run ended before its output, and shows retries", () => {
    const failed: RunDetail = { ...running, status: "failed", executing: false, error: "InternalServerError: 503" };
    const tl: Timeline = { ...base.timeline, in_flight: [], items: [
      item({ id: "retry:1", type: "retry", agent: "data", summary: "attempt 1 failed (server_error); retrying", status: "error",
        failure_category: "server_error", http_status: 503, retry_delay_ms: 500 }),
    ] };
    const built = buildTimeline(failed, tl);
    const data = agents(built.sections)[0];
    expect(data.state).toBe("stopped");
    expect(data.activities[0].details).toEqual(expect.arrayContaining([
      { label: "Failure category", value: "server_error" }, { label: "HTTP status", value: "503" }]));
  });

  it("reports a policy-gate block in the rail", () => {
    const blocked: RunDetail = { ...base.detail, status: "blocked",
      policy: { ...base.detail.policy!, violations: ["12 audience members lack marketing consent"] } };
    const stage = Object.fromEntries(buildTimeline(blocked, base.timeline).stages.map((s) => [s.key, s]));
    expect(stage.policy).toMatchObject({ state: "blocked", note: "1 violation(s)" });
    expect(stage.approval.state).toBe("skipped");
  });

  it("renders only allowlisted tool detail fields (never row previews or unknown keys)", () => {
    const tl: Timeline = { ...base.timeline, in_flight: [], items: [item({
      type: "tool_call", agent: "data", tool: "run_sql", status: "ok", summary: "query returned 2 rows", sql: "SELECT 1",
      detail: { total_rows: 2, preview: [{ first_name: "Ava", email: "a@b.c" }], secret_note: "x" },
    })] };
    const rows = agents(buildTimeline(base.detail, tl).sections)[0].activities[0].details;
    const text = JSON.stringify(rows);
    expect(rows.map((r) => r.label)).toEqual(["Tool", "SQL", "Rows matched"]);
    expect(text).not.toMatch(/Ava|a@b\.c|secret_note|preview/);
  });
});
