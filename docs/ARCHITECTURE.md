# AgentOps architecture

AgentOps is a platform for running AI agents that take actions on business data. It is demonstrated
with a four-agent customer data activation workflow, which works the way a reverse-ETL platform syncs
warehouse audiences to business tools. The agents are deliberately thin. Almost all of the code is the
**platform** underneath them: budgets, guardrails, retries, recovery, approvals and audit.

## Workflow

```
goal ──► planner ──► data agent ──► campaign agent ──► reviewer ──► policy gate ──► human ──► activation
          plan        audience SQL    2-3 variants      verdict      deterministic   approve    diff-sync to
                      (validated)     (validated)       (advisory)   (decides)       (hashed)   mock_crm
                                          ▲                │
                                          └── revise (≤1) ─┘
```

| Stage | Output | Validated by the platform |
|---|---|---|
| Planner | objective, audience brief, metric, channels | non-empty fields, ≥1 unique channel |
| Data agent | named audience SQL | static SQL policy, executes as `agent_readonly`, returns `customer_id`, no duplicates, non-empty |
| Campaign agent | subject, 2-3 variants, channel, send window | variant count, required fields, channel ∈ plan, no contact details, merge-tag allowlist |
| Reviewer | approve / revise / block | advisory only |
| Policy gate | violations list | consent, unsubscribes (email), PII in copy. **Overrides an approving reviewer** |
| Human | approve / reject | bound to a SHA-256 of the audience SQL + campaign |
| Activation | sync row (+added / −removed / unchanged) | requires current approval hash; diff against existing membership |

A failed validation goes back to the agent as an `is_error` tool result, and the agent corrects itself.

## Components

| Module | Responsibility |
|---|---|
| `agentops/gateway.py` | The only path to the model: budget reservation ledger, gateway-owned retries with per-attempt telemetry, cost attribution, refusal fallback, prompt caching |
| `agentops/agents.py` | The agent runtime (tool loop, per-turn checkpoints, heartbeat hook) and the four agent definitions |
| `agentops/tools.py` | Tool registry, SQL lexer + static policy, the hardened `agent_query` boundary, output validators, policy checks |
| `agentops/orchestrator.py` | Stage sequencing, resume, execution leases with fencing, policy gate, approvals, activation |
| `agentops/db.py` | Per-thread connections for two trust levels: platform role and `agent_readonly` |
| `agentops/api/` | FastAPI layer over the orchestrator: auth, rate limits, daily live cap, execution modes, persisted events, allowlisted responses (see [API.md](API.md)) |
| `evals/` | Dataset, scripted model, graders, report + regression gate (see [EVALS.md](EVALS.md)) |
| `web/` | Next.js dashboard (App Router, TypeScript, Tailwind). A backend-for-frontend: the browser talks only to the Next.js server, which holds the access code server-side and calls the API (see [web/README.md](../web/README.md)) |

Request path for the UI: browser → Next.js server (Server Actions + `GET /api/runs`) → FastAPI (single worker) → orchestrator → Postgres.

Single dependency: **Postgres** holds the platform's state, the trace tables and the (synthetic) warehouse.
There's no queue, cache or separate tracing backend. Row locks, advisory locks and leases cover coordination.

## Data model (`platform` schema)

| Table | Purpose |
|---|---|
| `runs` | Run state (stage outputs as JSONB), status, budget, **lease** (`lease_owner`, `lease_expires_at`), immutable `execution_mode` (live / simulated; NULL = created outside the API), `created_by` |
| `agent_checkpoints` | Append-only transcript per agent turn (`UNIQUE (run_id, agent, turn)`) |
| `llm_calls` | One row per **billed response**: tokens, cost, served model, `attempts` |
| `llm_attempts` | One row per **HTTP attempt**: failure category, status, retry delay, outcome |
| `budget_reservations` | Budget ledger: reserved → settled / released / unknown, overrun flag |
| `tool_calls` | Every tool call, including guardrail denials (`denied_by`) |
| `run_events` | Narrative events (orchestrator `emit()` stream + API actions) |
| `approvals` | Human decisions with the content hash they apply to |
| `audience_members`, `syncs` | Destination membership and per-activation diffs |

## Run lifecycle

```
queued ─claim─► running ──► awaiting_approval ─approve─► approved ─activate─► activated
                  │  ▲              │                       │
                  │  └── resume ────┤ reject ──► rejected   └─ content changed ─► awaiting_approval
                  ▼                 │
          failed / blocked          └─ (policy gate / reviewer) ──► blocked
```

More detail in [RELIABILITY.md](RELIABILITY.md) (budgets, retries, recovery, concurrency) and
[SECURITY.md](SECURITY.md) (trust boundaries, SQL, PII, approvals).
