# AgentOps HTTP API

A thin FastAPI layer over the existing orchestrator (`agentops/api/`). It adds HTTP access,
authentication, spend limits, execution modes and persisted events. **The orchestrator, gateway,
tools and CLI are unchanged**; the API calls the same functions the CLI does.

```bash
python -m agentops.api                 # single worker, http://127.0.0.1:8000  (OpenAPI docs at /docs)
python -m agentops.api.auth new reviewer-1   # mint an access code + its env entry
```

## Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/health` | public | Liveness + DB check |
| GET | `/api/config` | public | Live mode on/off, budgets, daily cap usage, demo goal, scenarios |
| GET | `/api/runs` | public | 50 most recent runs |
| GET | `/api/runs/{id}` | public | Run detail: plan, audience, campaign revisions, reviews, policy, approval, sync |
| GET | `/api/runs/{id}/timeline` | public | Ordered trace: events, model calls, tool calls, failed attempts |
| GET | `/api/runs/{id}/costs` | public | Per-agent cost/latency, budget ledger summary, failed attempts |
| GET | `/api/whoami` | code | The caller's principal (`access:<name>`) |
| POST | `/api/runs` | code | `{"mode":"simulated","scenario":"approve\|policy_block\|revise"}` or `{"mode":"live","goal":"..."}` → `202` |
| POST | `/api/runs/{id}/resume` | code | Resume a `failed`/`queued` run with its persisted mode → `202` |
| POST | `/api/runs/{id}/approve` | code | `{"expected_content_hash": "<64 hex>", "note"?: "..."}`: the hash from run detail `content_hash` (the content reviewed); `decided_by` = caller's identity |
| POST | `/api/runs/{id}/reject` | code | `{"reason": "..."}` (required, 1–500 chars after trimming) |
| POST | `/api/runs/{id}/activate` | code | No body. Sync the approved audience to `mock_crm`; the activator is the caller's identity |

Error codes: `401` missing/invalid code · `403` live disabled · `404` unknown run · `409` state
conflict (wrong status, lease held, approval invalidated, run not created via the API) · `422`
invalid body (unknown fields are rejected) · `429` rate limit / daily cap / auth lockout (with
`Retry-After`) · `503` no access codes configured, or all execution slots busy.

## Execution modes

| | `simulated` | `live` |
|---|---|---|
| Model | Scripted fixtures (the eval suite's scripted model) | Claude via the real gateway |
| Goal | Fixed demo goal, plus a scenario choice (scripted replies can't respond to custom text) | Any goal, up to 2,000 chars |
| Everything else | Real: gateway, ledger, guardrails, policy gate, approvals, activation | Real |
| Costs | `cost_basis: "synthetic"` (scripted token counts) | `cost_basis: "billed"` |
| Audience names | Prefixed `simulated_`, so they never touch live audience membership | As produced by the agent |
| Availability | Always (with an access code) | Only when `AGENTOPS_LIVE_ENABLED=1` **and** `ANTHROPIC_API_KEY` is set |

The mode is stored on `runs.execution_mode` when the run is created, and a database trigger
makes it **immutable**. Runs created outside the API (CLI, tests) have no mode: they're reported
as `"unknown"` (never as live) and the API refuses to mutate them.

`AGENTOPS_SIMULATION_STEP_DELAY_S` (default 0.75s) paces scripted replies so a UI can show
progress. It only adds delay; no extra activity is generated.

## Authentication

- Access codes are configured as `AGENTOPS_ACCESS_CODES="name=<sha256 hex>,..."`. Only hashes
  are stored; comparison is constant-time.
- Clients send `Authorization: Bearer <code>`. The **authenticated identity** (`access:<name>`)
  is what's recorded as `created_by` and `decided_by`. Bodies can't supply it (unknown fields → `422`).
- No codes configured → every mutation returns `503` (fails closed).
- Code names are visible in public run data (`created_by`, `decided_by`). Use role-like names
  (`reviewer-1`), not people's names.

## Limits

| Limit | Default | Scope |
|---|---|---|
| Reads | 120 / min | per IP |
| Mutations (incl. `whoami`) | 20 / min | per IP |
| Run creation + resume | 10 / hour | per IP |
| Failed access codes | 10 / 10 min → lockout | per IP; only *presented* bad codes count |
| Concurrent executions | 2 (`AGENTOPS_MAX_CONCURRENT_EXECUTIONS`) | process; reserved **before** the run row is created |
| Per-run budget | `AGENTOPS_RUN_BUDGET_USD` (1.00) | enforced by the gateway's reservation ledger; clients can't set it |
| **Daily live cap** | `AGENTOPS_DAILY_LIVE_CAP_USD` (5.00) | global, UTC day |

**How the daily cap works:** each live run *allocates* its full per-run budget against the cap
when it's created. The check and the insert run in one transaction under an advisory lock, so
concurrent requests serialize. The ledger already holds each run's spend to its budget, so
`sum(allocations) ≤ cap` implies `spend ≤ cap`. Resumes don't allocate again. The cap counts
API-created live runs only (CLI runs aren't counted).

Client IP is the socket peer. `X-Forwarded-For` is honoured **only** with
`AGENTOPS_TRUST_PROXY=1`, which must be set only behind a proxy you control (the Next.js
server in F1), or the per-IP limits can be spoofed.

## Decisions and activation (F3)

- **Approve only what you reviewed.** Run detail returns `content_hash`, the SHA-256 of the audience SQL and
  campaign. `approve` requires it as `expected_content_hash`; the orchestrator compares it *inside the run-row
  lock*, so if the content changed since it was reviewed the approval is refused (`409`) and nothing is recorded.
- **Rejection needs a reason** (`reason`, 1–500 chars), stored with the decision.
- **Activation requires** status `approved` **and** that the latest decision is an approval whose hash matches the
  current content (checked under the lock). Otherwise `409`. If the content changed after approval, the run goes
  back to `awaiting_approval`.
- **Failures:** activation is one transaction against `mock_crm` (same database). Any unexpected error rolls it
  back completely (no membership rows, no sync row) and returns `503 "Activation failed and was rolled back:
  nothing was synced. It is safe to retry."`.
- **Audit history in run detail** (oldest first):
  - `decisions[]`: every approval and rejection, with `decided_by`, `decided_at`, `note`, `content_hash_prefix`,
    `matches_current_content` and `state` (`current` | `superseded` | `invalidated`).
  - `syncs[]`: every sync with `activated_by` (`null` for CLI / pre-F3 syncs).
  - `activation_attempts[]`: every attempt (`succeeded` | `refused` | `failed`), by whom, when, and why.
    Failures record only the error *class*, never raw error text.
  The legacy `approval` / `sync` fields (latest only) remain.
- These records are durable: written by the orchestrator, not best-effort events, and **append-only**
  (database triggers reject `UPDATE`/`DELETE` on `approvals`, `syncs`, `activation_attempts`).

## Events and traces

`execute()` and `activate()` already accept an `emit` callback; the API passes one that saves to
`platform.run_events`, alongside API actions (created, execution started/finished, decisions).
Event writes use a **separate connection** and swallow their own errors, so they can't join,
block or abort orchestrator transactions or change execution (API-012).

The timeline merges `run_events`, `llm_calls`, `tool_calls` and failed `llm_attempts`, ordered by
time. It returns the full list (runs are small); there's no cursor yet.

Timeline fields added in F2:

- **`kind`** on event items (`tool`, `verdict`, `info`, `denied`, `error`, `resume`, `skip`, `think`,
  `created`, `execution`, `decision`, `activation`, …; an open set), `null` on other items. Orchestrator
  events of kind `tool`/`denied`/`error` under an agent name mirror that agent's `tool_call` items one to
  one, so clients may drop them. Reviewer verdicts are emitted under `reviewer` whatever the revision round.
- **`model` is `null` for simulated runs**, whose `llm_call` summary reads "scripted model reply". The
  scripted model echoes the configured model id, so repeating it would claim Claude ran. Live runs keep
  the reported model.
- **`in_flight`**: model calls awaiting a response, `[{agent, since}]`, read from open budget reservations.
  The gateway reserves just before sending and closes the reservation when the attempt ends (settled,
  released or unknown), so failures and timeouts clear it. A reservation left open by a crashed worker is
  excluded once its lease expires, or once a newer lease renewal exists (workers renew right before
  reserving, one call at a time).

**Redaction:** every string in run list, detail and timeline responses passes through email/phone redaction
(`[redacted email]`, `[redacted phone]`), the same patterns as the campaign-copy PII check. That covers
model-authored SQL, plans and rationales, and database error text that might echo a literal.

## What responses never contain

All response models are explicit allowlists (`extra="forbid"`), built field by field:
- **warehouse rows**: `run_sql` results are reduced to a row count; only aggregate/metadata
  tool outputs (schema row counts, audience profile, policy counts) are shown
- checkpoint transcripts, system prompts, full model requests
- access codes or their hashes, API keys, lease owners, raw ledger rows
- validation errors don't echo submitted values

Model-authored text **is** returned: plans, SQL, copy, rationales and the model's visible text
between tool calls. The model never sees contact details (masked upstream), but it does see
non-PII columns such as first names, which it could repeat. Clients must render this text as
plain text (it's untrusted model output).

## Single-worker assumption

Executions run on background threads in the API process, and rate-limit counters live in memory.
Run **one** uvicorn worker (`python -m agentops.api` passes an app object, which makes uvicorn
refuse `workers > 1`). The orchestrator's lease still prevents two processes from executing the
same run. Rate limits and the concurrency cap would just not be shared across processes. If the
process dies mid-run, the run stays leased for up to `LEASE_SECONDS` (15 min), then `resume` works.

## Known limitations (F0)

- **Rate limits are in memory**: they reset on restart and aren't shared across processes.
- **No sessions, CSRF or CORS handling in the API itself**: by design. Browsers use the Next.js
  server in `web/` (sessions, origin checks); the API stays on localhost / a private network.
- **No pagination or timeline cursor**: lists are capped (50 runs) and timelines are returned whole.
- **Simulated resume** restarts the scripted conversation numbering. Fine for the shipped
  scenarios (they fail, if at all, before any model call), but not for arbitrary mid-run failures.
- **Error text** (`runs.error`) is the stored exception message, including upstream API messages
  and request IDs.
- **`/docs` and `/openapi.json` are public** (they describe endpoints only). The frontend's types are generated
  from a committed snapshot of this schema; `tests/test_api_contract.py` fails if the snapshot drifts.
- **No separation of duties (demo limitation).** The same principal may create, approve and activate a run.
  With a single demo access code anything stricter would make the flow impossible to demonstrate.
- **Live mode is untested against the real API**: credits are deferred to F5. Live-path tests inject a
  scripted gateway.
