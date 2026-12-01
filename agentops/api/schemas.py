"""Request/response schemas. Every model is an explicit allowlist (extra="forbid"):
a field reaches a client only if it is declared here.

Never exposed: checkpoint transcripts, prompts/system text, warehouse rows (incl. masked
previews), lease owners, access codes or hashes, API keys, raw reservation rows.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Mode = Literal["live", "simulated", "unknown"]
Scenario = Literal["approve", "policy_block", "revise"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------
class CreateRunRequest(Strict):
    mode: Literal["live", "simulated"]
    goal: str | None = Field(default=None, max_length=2000)
    scenario: Scenario | None = None

    @field_validator("goal")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _combination(self):
        if self.mode == "live":
            if not self.goal:
                raise ValueError("live runs need a non-empty goal")
            if self.scenario is not None:
                raise ValueError("scenario applies to simulated runs only")
        else:
            if self.goal:
                raise ValueError("simulated runs use the fixed demo goal; omit `goal`")
        return self


class ApproveRequest(Strict):
    # The hash of the content (audience SQL + campaign) the reviewer saw: GET /api/runs/{id} -> content_hash.
    # The approval applies only if the run's content still matches it.
    expected_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str | None = Field(default=None, max_length=500)


class RejectRequest(Strict):
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a rejection reason is required")
        return v


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------
class CreatedRun(Strict):
    run_id: str
    execution_mode: Literal["live", "simulated"]
    status: str


class RunSummary(Strict):
    run_id: str
    goal: str
    status: str
    stage: str | None
    execution_mode: Mode
    simulated: bool
    created_at: datetime
    updated_at: datetime
    billed_usd: float


class Plan(Strict):
    objective: str
    audience_brief: str
    success_metric: str
    channels: list[str]
    constraints: list[str]


class Audience(Strict):
    name: str
    sql: str
    rationale: str
    size: int


class Variant(Strict):
    name: str
    body: str


class Campaign(Strict):
    revision: int
    channel: str
    subject: str
    variants: list[Variant]
    send_window: str
    rationale: str


class Review(Strict):
    revision: int
    decision: str
    issues: list[str]
    summary: str


class PolicyChecks(Strict):
    audience_size: int
    members_without_marketing_opt_in: int
    members_who_unsubscribed: int
    pii_detected_in_copy: bool
    violations: list[str]


class Approval(Strict):
    decision: str
    decided_by: str
    note: str | None
    decided_at: datetime
    content_hash_prefix: str
    matches_current_content: bool


class Decision(Strict):
    decision: str
    decided_by: str
    note: str | None            # approval note, or the rejection reason
    decided_at: datetime
    content_hash_prefix: str
    matches_current_content: bool
    # current: the decision in force; superseded: a later decision exists;
    # invalidated: an approval whose content changed afterwards (can never authorize activation)
    state: Literal["current", "superseded", "invalidated"]


class Sync(Strict):
    destination: str
    audience_name: str
    added: int
    removed: int
    unchanged: int
    status: str
    synced_at: datetime
    activated_by: str | None = None   # null for syncs made outside the API (CLI) or before F3


class ActivationAttempt(Strict):
    attempted_by: str | None
    outcome: Literal["succeeded", "refused", "failed"]
    reason: str | None          # refusal reason, or the failure's error class
    attempted_at: datetime


class RunDetail(Strict):
    run_id: str
    goal: str
    status: str
    stage: str | None
    error: str | None
    execution_mode: Mode
    simulated: bool
    scenario: Scenario | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    executing: bool
    budget_usd: float
    committed_usd: float
    billed_usd: float
    plan: Plan | None
    audience: Audience | None
    campaigns: list[Campaign]
    reviews: list[Review]
    policy: PolicyChecks | None
    approval: Approval | None
    sync: Sync | None
    # F3: the content a decision applies to, and the complete audit history (oldest first).
    content_hash: str | None
    decisions: list[Decision]
    syncs: list[Sync]
    activation_attempts: list[ActivationAttempt]


class TimelineItem(Strict):
    id: str
    at: datetime
    type: Literal["event", "llm_call", "tool_call", "retry"]
    agent: str
    summary: str
    status: Literal["ok", "error", "denied", "info"] = "info"
    # event: what kind of event this is (e.g. tool, verdict, info, denied, error, resume, skip, think,
    # created, execution, decision, activation). Open set; clients must tolerate unknown values.
    kind: str | None = None
    # llm_call. `model` is null for simulated runs: their replies come from the scripted model,
    # whatever model id it echoes, so naming a Claude model would be a false claim.
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    latency_ms: int | None = None
    attempts: int | None = None
    # tool_call
    tool: str | None = None
    sql: str | None = None
    detail: dict | None = None   # sanitized per tool (aggregates/metadata only)
    denied_by: str | None = None
    # retry
    failure_category: str | None = None
    http_status: int | None = None
    retry_delay_ms: int | None = None


class InFlightCall(Strict):
    agent: str
    since: datetime   # when the gateway reserved budget for the call, i.e. just before sending it


class Timeline(Strict):
    run_id: str
    execution_mode: Mode
    items: list[TimelineItem]
    # Model calls currently awaiting a response, from open budget reservations within the run's
    # active lease. Empty when nothing is in flight (incl. after failures, timeouts and crashes).
    in_flight: list[InFlightCall]


class AgentCost(Strict):
    agent: str
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


class Costs(Strict):
    run_id: str
    # billed = real API usage; synthetic = simulated run (scripted token counts); unknown = run not created via the API
    cost_basis: Literal["billed", "synthetic", "unknown"]
    budget_usd: float
    committed_usd: float
    billed_usd: float
    possibly_billed_usd: float
    open_reservations_usd: float
    overruns: int
    failed_attempts_by_category: dict[str, int]
    by_agent: list[AgentCost]


class PublicConfig(Strict):
    live_enabled: bool
    auth_configured: bool
    run_budget_usd: float
    daily_live_cap_usd: float
    daily_live_allocated_usd: float
    demo_goal: str
    scenarios: dict[str, str]


class WhoAmI(Strict):
    principal: str
