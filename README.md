# AgentOps

**Infrastructure for AI agents that take actions on business data**: durable execution, LLM budget enforcement,
read-only data access, deterministic policy, human approval bound to the exact content reviewed, and an audit
trail. Built on PostgreSQL and demonstrated with a customer data activation workflow.

[![evals](https://github.com/PreethiByregowda/agentops/actions/workflows/evals.yml/badge.svg)](https://github.com/PreethiByregowda/agentops/actions/workflows/evals.yml)
[![web](https://github.com/PreethiByregowda/agentops/actions/workflows/web.yml/badge.svg)](https://github.com/PreethiByregowda/agentops/actions/workflows/web.yml)

> AgentOps is an independent portfolio project. It is not used at, and contains no code or data from, my
> employer. Its customer data is synthetic, and its only destination (`mock_crm`) is simulated inside its own
> database: no external marketing system is ever contacted.

![AgentOps dashboard: start a simulated workflow, platform limits, and recent workflows by status](docs/images/dashboard.png)

---

## Why this exists

Most AI systems produce outputs: a prediction, a summary, a draft. Agents increasingly take **actions**: they
query warehouses, choose customers, and push data into other systems. That changes the engineering problem. The
hard parts stop being the model and become the platform around it.

AgentOps applies platform engineering principles to agentic systems. The design is informed by experience
building and operating AI data infrastructure, particularly around reliability, validation, observability, and
cost. Agent output is treated like untrusted incoming data: it is validated, constrained and audited before
anything acts on it.

An agent that acts on business data needs the guarantees of any production pipeline, plus a few that are
specific to models:

- **Durable execution.** Multi-step runs fail midway (timeouts, rate limits, crashes). They resume from
  checkpoints without repeating or double-billing completed work.
- **Bounded cost.** No model call is sent unless the run's budget covers its worst case; retries are owned and
  recorded by the platform.
- **Least-privilege data access.** Model-generated SQL is untrusted: it runs read-only, can't reach platform
  data, and personal data is masked before it returns to the model.
- **Deterministic policy.** An agent's opinion is not a policy. Consent and unsubscribe rules are enforced in
  code, and they override the reviewing agent.
- **Human approval of exactly what was reviewed.** An approval is bound to a hash of the content the person
  saw; if the content changes, the approval no longer counts.
- **Accountability and observability.** Every model call, tool call, decision and activation attempt is
  recorded: who did what, to which content, when, and at what cost.
- **Evidence, not claims.** A deterministic evaluation suite with a regression gate runs on every change.

The agents are deliberately simple. The platform underneath them is the engineering contribution.

## Demonstration use case: customer data activation

To exercise the platform, AgentOps needs a realistic workflow where agents take consequential actions. Customer
data activation fits: an audience is pushed to a downstream system (here, the simulated `mock_crm`), so mistakes
would mean messaging people without consent, leaking personal data, or overspending. It's a test case for the
platform, not the product.

The built-in scenario takes a business objective, *"Win back customers who stopped ordering but still engage
with our emails"*, through four agents, a policy gate and a person:

```mermaid
flowchart LR
    goal([Business objective]) --> P[Planner<br/>objective, audience brief,<br/>metric, channels]
    P --> D[Data agent<br/>explores schema, writes and<br/>validates audience SQL]
    D --> C[Campaign agent<br/>subject + 2–3 variants,<br/>channel, send window]
    C --> R[Reviewer<br/>approve / revise / block<br/>advisory only]
    R -- revise, at most once --> C
    R --> G{Policy gate<br/>consent, unsubscribes,<br/>PII in copy}
    G -- violations --> B([Blocked])
    G -- pass --> H{Human review}
    H -- reject, reason required --> X([Rejected])
    H -- approve, bound to content hash --> A[Activation<br/>explicitly confirmed]
    A --> M[(mock_crm<br/>simulated destination)]
```

1. **Planner** turns the objective into a structured plan: objective, audience brief, success metric and channels.
2. **Data agent** inspects the warehouse schema, writes audience SQL, runs it through the SQL policy as a
   read-only role, and submits a named audience (validated: returns `customer_id`, no duplicates, not empty).
3. **Campaign agent** reads an aggregate audience profile and writes a subject line plus 2–3 variants
   (validated: allowed channel, no contact details, only the `{{first_name}}` merge tag).
4. **Reviewer** gives an advisory verdict and can request one revision.
5. **Policy gate** runs deterministic consent, unsubscribe and PII checks. It **overrides an approving reviewer**.
6. **A person** approves or rejects. An approval is bound to a SHA-256 hash of the exact audience SQL and
   campaign they reviewed.
7. **Activation** is a separate, confirmed step that diff-syncs the audience into `mock_crm` and records
   exactly how many members were added, removed and unchanged.

When an agent's output fails validation, the platform returns it to the agent as a tool error and the agent
corrects itself.

![Run view after activation: simulated-execution notice, stage rail, policy results, the in-force approval bound to a content hash, and the mock_crm sync result with its audit record](docs/images/governance-activation.png)

<sub>An activated simulated run. The sync reports +0 / −0 / 758 unchanged because `mock_crm` already held this
audience: activation is an idempotent diff, and it records exactly what changed.</sub>

## Demo

All screenshots are real captures of the app running locally in **simulated mode**: agent replies are
scripted fixtures, costs are synthetic, and the warehouse is generated data. Everything else (SQL guardrails,
validation, the policy gate, approvals, activation and the audit trail) ran for real.

To try it yourself, follow [Getting started](#getting-started), sign in, and run each scenario:

| Scenario | What it shows |
|---|---|
| **Approved path** | All four agents, a passed policy gate, then human approval and a confirmed activation to `mock_crm` |
| **Revision loop** | The reviewer requests a revision, the campaign agent rewrites the copy, and the reviewer approves |
| **Governance block** | The reviewer approves, but the deterministic policy gate blocks the audience on consent and unsubscribes |

<!-- Demo video: unlisted YouTube link + thumbnail go here after the recording is reviewed. -->

## Architecture

```mermaid
flowchart TB
    subgraph browser[Browser]
        UI[Dashboard and execution view]
    end

    subgraph web["Next.js 16 · web/ (backend-for-frontend)"]
        SA[Server Actions<br/>sign in · create · approve · reject · activate]
        RR[Read routes<br/>runs · run detail · timeline]
        SC[[Sealed session cookie<br/>AES-256-GCM, httpOnly]]
    end

    subgraph api["FastAPI · agentops/api (single worker)"]
        AUTH[Access-code auth<br/>rate limits · daily live cap]
        EX[Executor<br/>simulated or live mode]
        PR[Presenter<br/>response allowlists · PII redaction]
    end

    CLI[CLI<br/>python -m agentops]

    subgraph core["Orchestrator · agentops/orchestrator.py"]
        OR[Stage sequencing · resume<br/>execution leases + fencing]
        AG[Agent runtime · agents.py<br/>Planner → Data → Campaign → Reviewer]
        PG[Deterministic policy gate]
        GOV[decide / activate<br/>row lock · content-hash check]
    end

    GW[Model gateway · gateway.py<br/>budget reservation · retries · usage + cost]
    TL[Tools · tools.py<br/>SQL lexer + policy · PII masking · validators]
    LLM[(Claude API<br/>or scripted model in simulated mode)]

    subgraph db["PostgreSQL 16 (single dependency)"]
        WH[(warehouse<br/>synthetic customers, orders, email events)]
        ST[(platform state<br/>runs · checkpoints · leases · budget ledger)]
        OB[(observability<br/>llm_calls · llm_attempts · tool_calls · run_events)]
        AU[(append-only audit<br/>approvals · syncs · activation_attempts)]
        CRM[(mock_crm membership<br/>audience_members)]
    end

    UI --> SA & RR
    SA & RR --> AUTH
    AUTH --> EX & PR
    EX --> OR
    CLI --> OR
    OR --> AG --> GW --> LLM
    AG --> TL
    TL -- agent_readonly role, read-only txn --> WH
    OR --> PG --> GOV
    OR --> ST
    GW --> OB
    TL --> OB
    GOV --> AU
    GOV --> CRM
    PR --> ST & OB & AU
```

- **The browser never calls FastAPI and never holds credentials.** The Next.js server keeps the access code in an
  encrypted `httpOnly` cookie and calls the API with it.
- **PostgreSQL is the only infrastructure dependency.** It holds the platform state, the traces, the audit records
  and the synthetic warehouse. Coordination uses row locks, advisory locks and leases; there is no separate
  queue, cache or tracing backend.
- **Two database trust levels.** The platform uses its own role; every model-generated query runs as
  `agent_readonly`, which can only `SELECT` from the `warehouse` schema.

More detail: [Architecture](docs/ARCHITECTURE.md) · [Reliability](docs/RELIABILITY.md) ·
[Security](docs/SECURITY.md) · [HTTP API](docs/API.md) · [Evaluations](docs/EVALS.md) · [Web app](web/README.md)

## Key capabilities

The agents are deliberately simple; these are the platform capabilities that make their actions safe.

### Durable execution and recovery
- Every agent turn is checkpointed. A failed run resumes at the first incomplete stage and, within it, at the
  agent's last completed turn; completed stages are never re-run.
- **Execution leases with fencing**: only one worker executes a run at a time, an expired lease can be taken
  over, and a superseded worker cannot write run state.

### LLM budgets and retries
- The gateway is the only path to the model. Before sending, it **reserves the worst-case cost** against the
  run's budget under a row lock, lowers `max_tokens` to fit, or refuses the call. Afterwards it settles the
  actual cost, and flags overruns.
- Gateway-owned retries with per-attempt records (rate limit, overload, server error, timeout, connection),
  `Retry-After` support, and conservative accounting for timeouts that may have been billed.
- Usage and cost per call (tokens, latency, served model, attempts), prompt caching and server-side
  refusal fallback.

### Read-only data access and PII protection
- **Static policy**: a Postgres-aware lexer (comments, dollar-quoting, `E''` escapes, quoted identifiers)
  enforces a single `SELECT`/`WITH` statement with no writes, no dangerous functions and no platform or
  catalog schemas. Every denial is audited.
- **Database boundary** (holds even with the static policy bypassed): the `agent_readonly` role, a read-only
  transaction that is always rolled back, a statement timeout, and a single prepared statement.
- Query results mask `email` and `phone` before they reach the model; the campaign agent sees aggregates only.
- Campaign copy containing email addresses or phone-like patterns is rejected.
- API responses pass through field allowlists and email/phone redaction.

### Deterministic policy enforcement
- Deterministic policy gate (marketing consent, email unsubscribes, PII in copy) that overrides the reviewer.

### Human approval bound to reviewed content
- **Content-bound approval**: approving requires the hash of the content that was reviewed, checked inside the
  run-row lock. If the audience or campaign changed, the approval is refused and nothing is recorded.
- Rejection requires a reason. Identity always comes from the authenticated principal, never the request body.

### Audited activation
- Activation requires the latest decision to be an approval matching the **current** content hash, and is
  refused after a rejection, a content change, or direct database tampering of the run status.
- Activation is one transaction: membership changes, the sync record and its audit record commit together or
  not at all. A failure rolls back completely, is audited, and is safe to retry. Duplicate and concurrent
  activations are refused and audited.
- `approvals`, `syncs` and `activation_attempts` are **append-only** at the application level: database triggers
  reject `UPDATE` and `DELETE`, so invalidated approvals and refused or failed attempts remain in the history.
  This guards against application bugs and ordinary writes, not against a database administrator (see
  [Limitations](#limitations-and-scope)).

### Execution timeline and observability
- Persisted run events, model calls, failed attempts and tool calls (including guardrail denials) form an ordered
  timeline per run, with per-agent cost and latency and the budget ledger.
- The web execution view shows a stage rail, an expandable timeline of each agent's actual output, policy
  results, and the full decision, sync and activation-attempt history. Simulated runs and synthetic costs are
  always labeled as such.

![Execution timeline: planner output, then the data agent inspecting the schema and running a read-only SQL query (details expanded), the submitted audience, and the platform's validation](docs/images/execution-timeline.png)

### Automated evaluations and regression testing
- 107 cataloged evaluation cases (planner, data, campaign, reviewer, platform, budget, retries, SQL security,
  concurrency, API) bound to pytest tests, with a JSON + Markdown report and a **regression gate** against a
  committed baseline. See the [sample report](docs/sample-eval-report.md).
- Critical safeguards were mutation-tested: each was disabled in turn and a test had to fail.

### Multi-agent orchestration, deliberately simple
- The agents are intentionally thin: their outputs are validated by the platform like any untrusted input.
- Four agents with typed tools (`describe_schema`, `run_sql`, `submit_audience`, `get_audience_profile`,
  `submit_campaign`, `run_policy_checks`, `submit_review`). Each submission is validated by the platform, and
  invalid output goes back to the agent as an error to correct.
- Fixed stage order in code, with one reviewer-driven revision loop.

## Technology stack

| Layer | Technology | Role |
|---|---|---|
| Agents and platform | Python 3.13, Anthropic Python SDK | Agent runtime, orchestrator, gateway, tools, CLI |
| API | FastAPI, Uvicorn, Pydantic | HTTP API: auth, rate limits, execution modes, allowlisted responses |
| Database | PostgreSQL 16 (Docker), psycopg 3 | Platform state, traces, audit, synthetic warehouse, mock destination |
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4 | Dashboard and execution view; backend-for-frontend |
| API contract | OpenAPI snapshot + `openapi-typescript` | Frontend types generated from the real API schema |
| Testing | pytest, Vitest, Testing Library | Scripted evals, API and security tests, frontend unit and component tests |
| CI | GitHub Actions | Eval suite + regression gate; frontend lint, types, tests, builds, bundle and shell checks |

## Getting started

**Prerequisites:** Docker, Python 3.13, Node.js 24. No Anthropic API key is needed for the simulated demo or
the test suite.

### 1. Database

```bash
docker compose up -d        # PostgreSQL 16 on 127.0.0.1:5433 (IPv4 loopback only)
```

On first start, the container creates the schemas, seeds the synthetic warehouse (5,000 customers), creates the
`agent_readonly` role, and applies every file in `db/migrations/`.

The migrations only run automatically on a **new** volume. To upgrade an existing database, apply them
(they are idempotent):

```bash
for f in db/migrations/*.sql; do
  docker exec -i agentops-postgres psql -v ON_ERROR_STOP=1 -U agentops -d agentops < "$f"
done
```

### 2. Backend

```bash
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                   # defaults match docker-compose.yml

python -m agentops.api.auth new demo-reviewer
# prints an access code (keep it) and an env entry: demo-reviewer=<sha256>
# put that entry in .env:  AGENTOPS_ACCESS_CODES=demo-reviewer=<sha256>

python -m agentops.api                 # http://127.0.0.1:8000 (always a single worker)
```

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` / `AGENT_DATABASE_URL` | local Docker database | Platform role / least-privilege role for agent SQL |
| `AGENTOPS_ACCESS_CODES` | empty (all mutations disabled) | `name=<sha256>` entries from `agentops.api.auth new` |
| `AGENTOPS_RUN_BUDGET_USD` | `1.00` | Per-run spend ceiling enforced by the gateway |
| `AGENTOPS_LIVE_ENABLED` | `0` | Live (real Claude) execution; also requires `ANTHROPIC_API_KEY` in the environment |
| `AGENTOPS_DAILY_LIVE_CAP_USD` | `5.00` | Global daily cap on live runs |
| `AGENTOPS_MODEL` | `claude-opus-5-5` | Model for live runs |

See [`.env.example`](.env.example) for the full list.

### 3. Frontend

```bash
cd web
npm ci
cp .env.example .env.local
# set AGENTOPS_SESSION_SECRET (32+ characters), for example:
#   node -e "console.log(require('crypto').randomBytes(48).toString('base64url'))"
npm run dev                            # http://localhost:3000
```

`AGENTOPS_API_URL` defaults to `http://127.0.0.1:8000`. Browsing works signed out. Sign in with the access code
from step 2 to create a **simulated** workflow (scenarios: `approve`, `policy_block`, `revise`), then approve or
reject it and activate it to `mock_crm`.

Simulated runs replace only the model, with scripted replies from the eval suite. The gateway, budget ledger,
guardrails, policy gate, approvals and activation all run for real.

### 4. CLI (optional)

```bash
python -m agentops runs                         # recent runs
python -m agentops show <run_id>                # cost, tools, retries for one run
python -m agentops approve <run_id> --by <name> [--note "..."]
python -m agentops reject <run_id> --by <name> [--note "..."]
python -m agentops activate <run_id>
python -m agentops run "<objective>"            # LIVE: calls Claude, needs ANTHROPIC_API_KEY and costs money
python -m agentops resume <run_id>
```

### 5. Tests

```bash
pytest -q                                   # scripted suite; uses a separate agentops_test database
python -m evals.report --check              # report + regression gate vs evals/baseline.json

cd web
npm run lint && npm run typecheck && npm test
npm run build && npm run check:bundle       # no server-only names or secrets in browser assets
npm run check:shell                         # after a build: no session-dependent content prerendered
```

The test suite needs the Docker database running; it creates and resets its own `agentops_test` database.

## Testing and quality

| Suite | What it checks | Runs |
|---|---|---|
| **Scripted evals** (deterministic) | 253 pytest tests over 107 cataloged cases: agent output validation, end-to-end workflow, PII, approvals, budgets and ledger, retries, adversarial SQL against both security layers, concurrency (leases, fencing, concurrent approvals and activations), HTTP API (auth, identity, allowlists, rate limits, daily cap), timeline, audited activation, API contract | Every push and PR |
| **Regression gate** | Fails on any critical failure, or any test that passed in the committed baseline and now fails | Every push and PR |
| **Frontend** | ESLint, TypeScript, 82 Vitest tests (Server Actions, session sealing, components, timeline, governance), production build, client-bundle secret scan, static-shell check, full-page production checks (signed in and out, against a stub API) | Every push and PR |
| **Live evals** (real Claude) | Model quality against the real API | **Opt-in** (`AGENTOPS_LIVE=1`, manual CI dispatch). **Never executed yet**; skipped by default |

"Scripted" means the model is replaced with fixtures that drive specific behaviors (good output, invalid output,
retries, refusals, timeouts). The tests therefore verify the platform's guarantees, not model quality. Browser
end-to-end checks were run locally during development; they are not part of CI.

## Limitations and scope

- **Simulated destination.** `mock_crm` is a table in AgentOps' own database. No external CRM or marketing system
  is contacted, and there are no real integrations.
- **Live Claude behavior is unverified.** Live mode and the live eval tier are implemented but have never been
  executed against the real API. Model quality is unmeasured; all reported results come from scripted runs.
- **No separation of duties.** The same authenticated principal can create, approve and activate a run (a
  deliberate demo choice with a single access code). A production deployment should require a different approver.
- **Audit protection is application-level.** The append-only triggers block `UPDATE` and `DELETE` from ordinary
  operations, but not `TRUNCATE`, and a database superuser can disable them. In the local setup the application
  connects as the development superuser (`agentops`); a separate, restricted application role is planned hardening.
- **Synthetic data only.** The warehouse is generated by `db/init/02_seed.sql`; no real customer data is used.
- **Single process.** The API runs as one worker with executions on threads and in-memory rate limits. Leases
  and locks live in Postgres, but multi-process and multi-host execution are untested, and there is no worker
  pool, scheduler or load testing.
- **Shared client IP behind the web app.** FastAPI sees all browser traffic as the Next.js server, so per-IP rate
  limits and the sign-in lockout act globally unless a verified client IP is forwarded (not enabled).
- **No Content-Security-Policy** in the web app yet (basic security headers only).
- **Fixed workflow shape.** The planner produces a structured brief; the stage order is fixed in code rather than
  model-decomposed. Simulated mode uses the fixed demo objective with three scenarios.

Further known gaps (budget-bound assumptions, timeout accounting, lease-fencing granularity) are listed in
[docs/EVALS.md](docs/EVALS.md#known-gaps-and-limitations-current) and [docs/RELIABILITY.md](docs/RELIABILITY.md#known-limitations).

## Repository layout

```
agentops/            Orchestrator, agents, gateway, tools, DB access, CLI
agentops/api/        FastAPI layer: auth, rate limits, execution modes, presenter, events
db/init/             Base schema, synthetic warehouse seed, migration runner
db/migrations/       Idempotent migrations 001–004 (approval hash, reliability, API, activation audit)
evals/               Eval dataset, scripted model, scenarios, report and regression gate
tests/               Scripted suite (pytest) and opt-in live evals
web/                 Next.js dashboard (backend-for-frontend)
docs/                Architecture, reliability, security, API and evaluation documentation
.github/workflows/   CI: evals.yml (backend) and web.yml (frontend)
```
