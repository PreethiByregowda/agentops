// Test-only fixtures shaped by the generated API types. Never imported by application code.
import type { PublicConfig, RunSummary } from "@/lib/api/types";

export function runFixture(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: "00000000-0000-4000-8000-000000000001",
    goal: "Test goal",
    status: "awaiting_approval",
    stage: "review",
    execution_mode: "simulated",
    simulated: true,
    created_at: "2026-11-30T12:00:00Z",
    updated_at: "2026-11-30T12:00:05Z",
    billed_usd: 0.0123,
    ...overrides,
  };
}

export function configFixture(overrides: Partial<PublicConfig> = {}): PublicConfig {
  return {
    live_enabled: false,
    auth_configured: true,
    run_budget_usd: 1,
    daily_live_cap_usd: 5,
    daily_live_allocated_usd: 0,
    demo_goal: "Demo goal for tests",
    scenarios: { approve: "Approve scenario", policy_block: "Block scenario", revise: "Revise scenario" },
    ...overrides,
  };
}
