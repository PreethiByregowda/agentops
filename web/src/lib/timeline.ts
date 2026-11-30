/**
 * Turn the API's run detail + timeline into display sections and a stage rail.
 *
 * Honesty rules (F2):
 *  - Only items the API returned are shown. Nothing is reconstructed: a run with no recorded
 *    events shows no events. Agent and stage states are derived from data present (outputs,
 *    recorded activity, in-flight reservations, run status) and say so when unknown.
 *  - Orchestrator `tool` events mirror tool_call items one-to-one, so they are dropped (not
 *    hidden information: the tool_call carries the same facts plus more).
 *  - Section start times are *estimated* (first model call's completion time minus its latency).
 *  - Unknown item types, event kinds and statuses render generically with their raw label.
 */
import type { RunDetail, Timeline, TimelineItem } from "@/lib/api/types";
import { isActive } from "@/lib/status";

export const AGENTS = ["planner", "data", "campaign", "reviewer"] as const;
export type AgentKey = (typeof AGENTS)[number];

export const AGENT_LABELS: Record<AgentKey, string> = {
  planner: "Planner",
  data: "Data agent",
  campaign: "Campaign agent",
  reviewer: "Reviewer",
};

const TOOL_TITLES: Record<string, string> = {
  describe_schema: "Inspected the warehouse schema",
  run_sql: "Ran a read-only SQL query",
  get_audience_profile: "Profiled the audience (aggregates only)",
  run_policy_checks: "Ran deterministic policy checks",
  submit_plan: "Submitted the plan",
  submit_audience: "Submitted the audience",
  submit_campaign: "Submitted the campaign",
  submit_review: "Submitted the review",
};

export type DetailRow = { label: string; value: string; mono?: boolean; block?: boolean };

export type Activity = {
  id: string;
  at: string;
  type: TimelineItem["type"] | string;
  tone: "model" | "tool" | "event" | "retry" | "other";
  status: TimelineItem["status"] | string;
  title: string;
  text: string | null; // extra free text (e.g. an agent note or error), rendered as plain text
  badge: string | null; // raw kind/type label for unrecognised items
  details: DetailRow[];
};

export type AgentState = "completed" | "running" | "stopped" | "incomplete";

export type AgentSection = {
  kind: "agent";
  key: string;
  agent: AgentKey;
  revision: number;
  continued: boolean;
  title: string;
  state: AgentState;
  activities: Activity[];
  estimatedStart: string | null;
  lastActivityAt: string | null;
  inFlightSince: string | null;
  output: AgentOutput | null;
};

export type PlatformSection = { kind: "platform"; key: string; activities: Activity[] };
export type Section = AgentSection | PlatformSection;

export type AgentOutput =
  | { kind: "plan"; plan: NonNullable<RunDetail["plan"]> }
  | { kind: "audience"; audience: NonNullable<RunDetail["audience"]> }
  | { kind: "campaign"; campaign: RunDetail["campaigns"][number] }
  | { kind: "review"; review: RunDetail["reviews"][number] };

export type StageState = "done" | "running" | "waiting" | "blocked" | "stopped" | "not_reached" | "skipped";
export type Stage = { key: string; label: string; state: StageState; note: string };

export type BuiltTimeline = { sections: Section[]; stages: Stage[]; active: boolean; hasRecordedEvents: boolean };

/** "campaign.r1" -> { agent: "campaign", revision: 1 }; platform/api/human -> null. */
export function parseAgent(agent: string): { agent: AgentKey; revision: number } | null {
  const [base, rev] = agent.split(".");
  if (!(AGENTS as readonly string[]).includes(base)) return null;
  const revision = rev && /^r\d+$/.test(rev) ? Number(rev.slice(1)) : 0;
  return { agent: base as AgentKey, revision };
}

export function isRunActive(detail: Pick<RunDetail, "status" | "executing">, timeline?: Pick<Timeline, "in_flight">) {
  return isActive(detail.status) || detail.executing || (timeline?.in_flight.length ?? 0) > 0;
}

function n(v: number | null | undefined, unit = ""): string | null {
  return v === null || v === undefined ? null : `${v.toLocaleString("en-US")}${unit}`;
}

function detailRows(item: TimelineItem, simulated: boolean): DetailRow[] {
  const rows: DetailRow[] = [];
  const push = (label: string, value: string | null, opts: Partial<DetailRow> = {}) => {
    if (value !== null && value !== "") rows.push({ label, value, ...opts });
  };
  if (item.type === "llm_call") {
    push("Model", simulated ? "Scripted model (simulated)" : item.model ?? "not reported");
    push("Input tokens", n(item.input_tokens));
    push("Output tokens", n(item.output_tokens));
    push("Latency", n(item.latency_ms, " ms"));
    push("Attempts", n(item.attempts));
    if (item.cost_usd !== null && item.cost_usd !== undefined) {
      push("Cost", `$${item.cost_usd.toFixed(4)}${simulated ? " (synthetic)" : ""}`);
    }
  }
  if (item.type === "tool_call") {
    push("Tool", item.tool ?? null, { mono: true });
    push("Latency", n(item.latency_ms, " ms"));
    push("Blocked by policy", item.denied_by ?? null, { mono: true });
    if (item.sql) rows.push({ label: "SQL", value: item.sql, mono: true, block: true });
    rows.push(...toolDetailRows(item.detail));
  }
  if (item.type === "retry") {
    push("Failure category", item.failure_category ?? null);
    push("HTTP status", n(item.http_status));
    push("Retry delay", n(item.retry_delay_ms, " ms"));
    push("Latency", n(item.latency_ms, " ms"));
  }
  return rows;
}

/** Only known, aggregate-only detail shapes are rendered; anything else is ignored. */
function toolDetailRows(detail: TimelineItem["detail"]): DetailRow[] {
  if (!detail || typeof detail !== "object") return [];
  const d = detail as Record<string, unknown>;
  const rows: DetailRow[] = [];
  const num = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-US") : null);
  const counts = (v: unknown, key: string) =>
    Array.isArray(v)
      ? v
          .filter((x) => x && typeof x === "object")
          .map((x) => `${String((x as Record<string, unknown>)[key] ?? "?")}: ${num((x as Record<string, unknown>).n ?? (x as Record<string, unknown>).orders) ?? "?"}`)
          .join(", ")
      : null;
  if ("total_rows" in d && num(d.total_rows)) rows.push({ label: "Rows matched", value: num(d.total_rows)! });
  if (d.tables && typeof d.tables === "object") {
    rows.push({
      label: "Tables (row counts)",
      value: Object.entries(d.tables as Record<string, unknown>).map(([t, c]) => `${t}: ${num(c) ?? "?"}`).join(", "),
    });
  }
  if (num(d.size)) rows.push({ label: "Audience size", value: num(d.size)! });
  const countries = counts(d.top_countries, "country");
  if (countries) rows.push({ label: "Top countries", value: countries });
  const tiers = counts(d.plan_tiers, "plan_tier");
  if (tiers) rows.push({ label: "Plan tiers", value: tiers });
  const categories = counts(d.top_categories, "category");
  if (categories) rows.push({ label: "Top categories", value: categories });
  if (num(d.avg_lifetime_value_usd)) rows.push({ label: "Avg lifetime value", value: `$${num(d.avg_lifetime_value_usd)}` });
  if (num(d.avg_days_since_last_order)) rows.push({ label: "Avg days since last order", value: num(d.avg_days_since_last_order)! });
  if (num(d.audience_size)) rows.push({ label: "Audience checked", value: num(d.audience_size)! });
  if ("members_without_marketing_opt_in" in d) rows.push({ label: "Members without consent", value: num(d.members_without_marketing_opt_in) ?? "?" });
  if ("members_who_unsubscribed" in d) rows.push({ label: "Members who unsubscribed", value: num(d.members_who_unsubscribed) ?? "?" });
  if (typeof d.pii_detected_in_copy === "boolean") rows.push({ label: "Contact details in copy", value: d.pii_detected_in_copy ? "Detected" : "None" });
  return rows;
}

function toActivity(item: TimelineItem, simulated: boolean): Activity {
  const base = { id: item.id, at: item.at, type: item.type, status: item.status, details: detailRows(item, simulated) };
  switch (item.type) {
    case "llm_call":
      return { ...base, tone: "model", title: simulated ? "Scripted model reply" : "Model response",
        text: item.status === "error" ? item.summary : null, badge: null };
    case "tool_call": {
      const known = item.tool ? TOOL_TITLES[item.tool] : undefined;
      const title = item.status === "denied" ? `${known ?? item.tool ?? "Tool call"}: blocked`
        : item.status === "error" ? `${known ?? item.tool ?? "Tool call"}: rejected` : known ?? `Called ${item.tool ?? "a tool"}`;
      const text = item.status === "ok" ? (item.tool === "run_sql" ? item.summary : null) : item.summary;
      return { ...base, tone: "tool", title, text, badge: known ? null : item.tool ?? "tool" };
    }
    case "retry":
      return { ...base, tone: "retry", title: item.summary, text: null, badge: null };
    case "event": {
      const kind = item.kind ?? null;
      const titles: Record<string, string> = {
        verdict: "Reviewer verdict",
        think: "Agent note",
        resume: "Resumed from checkpoint",
        skip: "Skipped (already complete)",
        created: "Run created",
        execution: "Execution",
        decision: "Human decision",
        activation: "Activation",
        info: "Platform",
        denied: "Policy enforcement",
        error: "Error",
      };
      const known = kind !== null && kind in titles;
      return { ...base, tone: "event", title: known ? titles[kind!] : "Event", text: item.summary,
        badge: known ? null : kind ?? "event" };
    }
    default:
      return { ...base, tone: "other", title: "Recorded activity", text: (item as TimelineItem).summary, badge: String(item.type) };
  }
}

function isMirrorEvent(item: TimelineItem): boolean {
  // Agent.run emits one event per tool call (kinds tool/denied/error), duplicating tool_call items.
  return item.type === "event" && parseAgent(item.agent) !== null && ["tool", "denied", "error"].includes(item.kind ?? "");
}

function outputFor(detail: RunDetail, agent: AgentKey, revision: number): AgentOutput | null {
  if (agent === "planner" && detail.plan) return { kind: "plan", plan: detail.plan };
  if (agent === "data" && detail.audience) return { kind: "audience", audience: detail.audience };
  if (agent === "campaign") {
    const c = detail.campaigns.find((x) => x.revision === revision);
    return c ? { kind: "campaign", campaign: c } : null;
  }
  if (agent === "reviewer") {
    const r = detail.reviews.find((x) => x.revision === revision);
    return r ? { kind: "review", review: r } : null;
  }
  return null;
}

function estimateStart(items: TimelineItem[]): string | null {
  let best: number | null = null;
  for (const i of items) {
    const at = Date.parse(i.at);
    if (Number.isNaN(at)) continue;
    const start = i.type === "llm_call" && i.latency_ms ? at - i.latency_ms : at;
    best = best === null ? start : Math.min(best, start);
  }
  return best === null ? null : new Date(best).toISOString();
}

export function buildTimeline(detail: RunDetail, timeline: Timeline): BuiltTimeline {
  const simulated = timeline.execution_mode === "simulated";
  const active = isRunActive(detail, timeline);
  const items = [...timeline.items].sort((a, b) => a.at.localeCompare(b.at));

  type Draft = { kind: "agent"; agent: AgentKey; revision: number; raw: TimelineItem[] } | { kind: "platform"; raw: TimelineItem[] };
  const drafts: Draft[] = [];
  let lastReviewer: Extract<Draft, { kind: "agent" }> | null = null;

  for (const item of items) {
    if (isMirrorEvent(item)) continue;
    // A verdict is emitted under "reviewer" whatever the round; it belongs to the review it concludes.
    if (item.type === "event" && item.kind === "verdict" && lastReviewer) {
      lastReviewer.raw.push(item);
      continue;
    }
    const parsed = parseAgent(item.agent);
    const last = drafts[drafts.length - 1];
    if (parsed) {
      if (last?.kind === "agent" && last.agent === parsed.agent && last.revision === parsed.revision) last.raw.push(item);
      else drafts.push({ kind: "agent", ...parsed, raw: [item] });
      const current = drafts[drafts.length - 1];
      if (current.kind === "agent" && current.agent === "reviewer") lastReviewer = current;
    } else if (last?.kind === "platform") {
      last.raw.push(item);
    } else {
      drafts.push({ kind: "platform", raw: [item] });
    }
  }

  // In-flight calls (from open budget reservations) mark their agent's latest section, or open one.
  const inFlight = new Map<string, string>();
  for (const call of timeline.in_flight) {
    const parsed = parseAgent(call.agent);
    if (!parsed) continue;
    const key = `${parsed.agent}.${parsed.revision}`;
    inFlight.set(key, call.since);
    const lastForAgent = [...drafts].reverse().find((d) => d.kind === "agent" && d.agent === parsed.agent && d.revision === parsed.revision);
    if (!lastForAgent) drafts.push({ kind: "agent", ...parsed, raw: [] });
  }

  const seen = new Set<string>();
  const lastIndexOf = new Map<string, number>();
  drafts.forEach((d, i) => { if (d.kind === "agent") lastIndexOf.set(`${d.agent}.${d.revision}`, i); });

  const sections: Section[] = drafts.map((d, i) => {
    if (d.kind === "platform") return { kind: "platform", key: `platform-${i}`, activities: d.raw.map((x) => toActivity(x, simulated)) };
    const id = `${d.agent}.${d.revision}`;
    const isLatest = lastIndexOf.get(id) === i;
    const continued = seen.has(id);
    seen.add(id);
    const output = isLatest ? outputFor(detail, d.agent, d.revision) : null;
    const since = isLatest ? inFlight.get(id) ?? null : null;
    const isLastSection = i === drafts.length - 1;
    const state: AgentState = output ? "completed"
      : since || (active && isLastSection) ? "running"
      : ["failed", "blocked"].includes(detail.status) ? "stopped" : "incomplete";
    return {
      kind: "agent", key: `${id}-${i}`, agent: d.agent, revision: d.revision, continued,
      title: `${AGENT_LABELS[d.agent]}${d.revision ? ` · revision ${d.revision}` : ""}${continued ? " (continued)" : ""}`,
      state, activities: d.raw.map((x) => toActivity(x, simulated)),
      estimatedStart: estimateStart(d.raw), lastActivityAt: d.raw.length ? d.raw[d.raw.length - 1].at : null,
      inFlightSince: since, output,
    };
  });

  return {
    sections,
    stages: buildStages(detail, sections, active),
    active,
    hasRecordedEvents: timeline.items.some((i) => i.type === "event"),
  };
}

function buildStages(detail: RunDetail, sections: Section[], active: boolean): Stage[] {
  const agentState = (agent: AgentKey): StageState => {
    const mine = sections.filter((s): s is AgentSection => s.kind === "agent" && s.agent === agent);
    if (mine.some((s) => s.state === "running")) return "running";
    if (mine.length && mine[mine.length - 1].state === "completed") return "done";
    if (mine.length) return detail.status === "failed" ? "stopped" : active ? "running" : "stopped";
    return "not_reached";
  };
  const halted = ["failed", "blocked", "rejected"].includes(detail.status);
  const reviews = detail.reviews;
  const lastReview = reviews[reviews.length - 1];

  const stages: Stage[] = [
    { key: "planner", label: "Planner", state: agentState("planner"), note: detail.plan ? "Plan submitted" : "" },
    { key: "data", label: "Data agent", state: agentState("data"),
      note: detail.audience ? `${detail.audience.size.toLocaleString("en-US")} customers` : "" },
    { key: "campaign", label: "Campaign agent", state: agentState("campaign"),
      note: detail.campaigns.length > 1 ? `${detail.campaigns.length} versions` : detail.campaigns.length ? "Campaign submitted" : "" },
    { key: "reviewer", label: "Reviewer", state: agentState("reviewer"),
      note: lastReview ? `${lastReview.decision}${reviews.length > 1 ? ` (round ${reviews.length})` : ""}` : "" },
  ];

  const policy = detail.policy;
  stages.push(policy
    ? { key: "policy", label: "Policy gate", state: policy.violations.length ? "blocked" : "done",
        note: policy.violations.length ? `${policy.violations.length} violation(s)` : "Passed" }
    : { key: "policy", label: "Policy gate", state: halted ? "stopped" : "not_reached", note: "" });

  const a = detail.approval;
  let approval: Stage;
  if (detail.status === "awaiting_approval") {
    approval = { key: "approval", label: "Human approval", state: "waiting",
      note: a && !a.matches_current_content ? "Re-approval required (content changed)" : "Required: awaiting a human decision" };
  } else if (a?.decision === "approved") {
    approval = { key: "approval", label: "Human approval", state: "done", note: `Approved by ${a.decided_by}` };
  } else if (a?.decision === "rejected") {
    approval = { key: "approval", label: "Human approval", state: "blocked", note: `Rejected by ${a.decided_by}` };
  } else {
    approval = { key: "approval", label: "Human approval", state: halted ? "skipped" : "not_reached",
      note: halted ? "Not reached: run stopped earlier" : "Required before activation" };
  }
  stages.push(approval);

  const s = detail.sync;
  stages.push(s
    ? { key: "activation", label: "Activation", state: "done",
        note: `+${s.added.toLocaleString("en-US")} / -${s.removed.toLocaleString("en-US")} to ${s.destination}` }
    : { key: "activation", label: "Activation", state: detail.status === "approved" ? "waiting" : halted ? "skipped" : "not_reached",
        note: detail.status === "approved" ? "Approved, not yet activated" : "Locked until a human approves" });
  return stages;
}
