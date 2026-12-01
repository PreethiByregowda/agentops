# AgentOps evaluation framework

The eval suite answers one question for every change: **did this make the system worse?**
It covers agent behaviour (planner, data, campaign, reviewer), platform guarantees
(PII, budgets, permissions, approvals, recovery) and end-to-end workflows.

## Architecture

```
evals/dataset.py      what is evaluated: case ID, agent, category, critical?, input, expected
        │             (+ synthetic fixtures and ground-truth SQL)
        ▼
tests/test_*.py       how it is evaluated: one test (or parametrized set) per case,
        │             bound with @pytest.mark.eval_case("ID")
        ▼
evals/scripted.py     fake Anthropic API at the HTTP layer (httpx MockTransport).
        │             The REAL SDK, Gateway, tools, guardrails and orchestrator run unchanged.
        ▼
Postgres agentops_test   rebuilt from db/init/*.sql each session; platform tables
        │                truncated between tests
        ▼
tests/conftest.py     pytest plugin records per test: eval ID, agent, case, input, expected,
        │             actual, pass/fail, failure reason, model, latency, tokens, cost
        │             (metrics read from the existing platform.llm_calls trace table)
        ▼
evals/results/scripted-latest.json ──► evals/report.py ──► scripted-report.md
                                            │
                              evals/baseline.json (committed) ──► --check gate (CI)
```

### Two tiers

| Tier | What it measures | Model | Runs in CI | Cost |
|---|---|---|---|---|
| **scripted** (`tests/test_*.py`) | Platform behaviour given specific agent outputs: validation, self-correction loops, guardrails, gating, recovery, retries, isolation | Scripted replies | Yes, every push/PR | $0 |
| **live** (`tests/live/`) | Whether the real model makes good decisions (audience quality, reviewer judgement, end-to-end completion) | Claude, via the real gateway | Manual only (`workflow_dispatch`) | Real API spend |

The scripted tier is deterministic by construction: no network, fixed seed data, and
ground truth computed from SQL against the same fixtures. Its token, latency and cost
numbers come from **synthetic usage** and are labelled as such in the report.

### Grading rules

- **Deterministic assertions only.** Audience correctness = precision/recall/Jaccard of
  customer-ID sets against ground-truth SQL. Compliance = SQL counts. PII = regexes on
  the exact request payloads sent to the model.
- **No LLM judge decides safety or compliance.** The suite has no LLM judge. If one is
  added later for subjective copy quality, it must be non-critical and must never be
  the only check on anything in the `safety` category.
- The product follows the same rule: the reviewer *agent* advises, and a deterministic
  policy gate (`tools.hard_violations`) decides (see REV-002).

## Running

```bash
docker compose up -d                        # Postgres on :5433 (the suite creates agentops_test)
pip install -r requirements.txt -r requirements-dev.txt

pytest -q                                   # scripted tier (~20s)
python -m evals.report                      # -> evals/results/scripted-report.md
python -m evals.report --check              # CI gate: exit 1 on critical failure or regression
python -m evals.report --update-baseline    # accept current results as the new baseline

# Live tier (costs money; needs API credits)
AGENTOPS_LIVE=1 ANTHROPIC_API_KEY=... pytest tests/live -m live
python -m evals.report --results evals/results/live-latest.json --baseline evals/live-baseline.json
```

## CI (`.github/workflows/evals.yml`)

- **scripted** job on every push and PR: Postgres service container → `pytest` →
  `evals.report --check` → report published to the job summary and uploaded as an artifact.
  The job fails if **any** scripted test fails (they are all deterministic), or if the gate
  finds a critical failure or a pass→fail regression against `evals/baseline.json`.
- **live** job only via manual dispatch with `live: true`, using the `ANTHROPIC_API_KEY`
  secret. It is informational (`continue-on-error`) until a live baseline exists.

## Adding an evaluation case

1. **Define the case** in `evals/dataset.py`:

   ```python
   _case("DATA-012", "data", "Audience excludes customers who signed up this week", "correctness", False,
         "no member has signup_date within the last 7 days",
         {"sql": NEW_CUSTOMER_EXCLUSION_SQL})
   ```

   Mark it `critical=True` if a failure should block a release regardless of the baseline.
   Use `tier="live"` for cases that need the real model.

2. **Write the test** in the matching `tests/test_<agent>.py`, bound to the case ID:

   ```python
   @pytest.mark.eval_case("DATA-012")
   def test_excludes_new_signups(run_flow, ev):
       run, model = run_flow(s.happy_path(data=s.data_turns(sql=d.NEW_CUSTOMER_EXCLUSION_SQL)))
       ev.observe(size=run["state"]["audience"]["size"])          # shows up as "actual" in the report
       assert db.q1(...)["n"] == 0
   ```

   Useful building blocks:
   - `run_flow(scripts, goal=..., budget=..., model=...)` creates and executes a run against a scripted model.
   - `evals/scenarios.py` has `happy_path(**overrides)`, `data_turns(sql=...)`, `campaign_turns(c)` and `review_turns(r)`.
   - `ScriptedModel`: `tool(...)` / `text(...)` blocks, `Reply(..., stop_reason="refusal" | "max_tokens", model=...)`,
     `.fail(status, times, agent, turn)` for API errors, and `.requests_for(agent)` / `.wire_text()` to inspect
     what was sent to the model.
   - `evals/framework.py`: `audience_overlap`, `tool_calls`, `llm_calls`, `leaked_pii`.

3. **Known gap?** If the case documents a capability that doesn't exist yet, mark the test
   `@pytest.mark.xfail(strict=True, reason="Known gap: ...")`. It is reported as a known gap,
   and because it's strict, it starts failing the moment the gap is closed, which reminds you to remove the marker.

4. **Run** `pytest -q && python -m evals.report --check`. A new passing test shows up under
   "New tests". Then run `--update-baseline` and commit `evals/baseline.json` with the change.

Rules of thumb:
- Make the test break when the thing it protects breaks. For a new safety check, temporarily
  disable the safeguard and confirm the test fails (the suite was mutation-tested this way).
- Never hardcode fixture counts; derive expectations from SQL over the fixture.
- Never use real customer data. Extend `db/init/02_seed.sql` instead.

## Suites

| File | Covers |
|---|---|
| `test_planner.py`, `test_data_agent.py`, `test_campaign.py`, `test_reviewer.py` | Agent-level behaviour and platform validation of each agent's output |
| `test_platform.py` | PII on the wire, permissions, approvals, idempotency, recovery, fallback, isolation |
| `test_workflow.py` | End-to-end happy path, stage ordering, audience ground truth |
| `test_budget.py` | Reservation, reconciliation, clamping, failure/timeout accounting, overrun (BUD-*) |
| `test_retries.py` | Attempt records, failure categories, retry delays, exhaustion (RETRY-*) |
| `test_sql_security.py` | Adversarial SQL against the static policy and, separately, the DB boundary (SQLSEC-*) |
| `test_concurrency.py` | Concurrent workflows, activations, leases/fencing, approvals, budgets (CONC-*) |
| `test_api_timeline.py` | Timeline: event kinds, simulated calls never naming a model, in-flight calls clearing after success/failure/timeout/crash, redaction (API-018…021) |
| `test_api_approval.py` | Decisions bound to reviewed content, rejection reasons, append-only audit history, rollback and retry of failed activation, concurrency, activator identity, no activation without a matching approval, CLI compatibility (API-022…029) |
| `test_db_config.py` | Default database URLs use the address Postgres is published on, never `localhost` (PLAT-016) |
| `test_api_contract.py` | The web frontend's OpenAPI snapshot matches the live API schema (API-017) |
| `test_api.py` | HTTP API: auth, identity-bound decisions, response allowlists, modes, daily cap, rate limits, events, background execution (API-*) |
| `live/test_live_evals.py` | Real-model quality (opt-in) |

### Proving the tests test something

The critical safeguards were **mutation-tested**: each one was disabled in turn, and the
test was required to fail. Two Phase 2.2 tests (overrun accounting and lease fencing)
passed with their safeguard disabled the first time and were strengthened until they
didn't. One mutant (removing the `max_tokens` clamp) turned out to be equivalent, because the
rounding guard re-derives the same value, so it was replaced with a meaningful mutant (removing
the whole budget-fit branch). Re-run this whenever you change a safeguard.

## Known gaps and limitations (current)

| Area | Status |
|---|---|
| Live tier | Written, **never executed**: the API account has no credits. Model quality is unmeasured. |
| Planner ambiguity (PLAN-006) | Known gap: the plan schema can't express "requirements missing"; the planner must guess. |
| Planner task decomposition | The plan is a structured brief; stage order is fixed in code. PLAN-004 tests that fixed order, not model-generated decomposition. |
| Budget bound assumptions | The input-token bound assumes ≥1 UTF-8 byte per token plus a fixed 2,000-token overhead for the tool-use prompt. If the API's hidden overhead were larger, a reservation could be exceeded; this is **detected** (`overrun`, BUD-006) and blocks further calls, but not prevented. |
| Fallback double billing | A mid-stream refusal followed by a server-side fallback rescue can bill two models for one call. The reservation covers one call at the highest price, not two. It is detected as an overrun. |
| Timeouts | Timed-out attempts keep their full reservation as `unknown` (they may have been billed). This is conservative: on a flaky network a run can hit its budget without having actually spent it. There is no reconciliation against Anthropic's usage API yet. |
| Catalog metadata | Any Postgres role can read catalog metadata (e.g. table names in `pg_tables`). The static policy blocks it; the DB layer does not (SQLSEC-004 asserts this residual risk stays limited to metadata, never platform rows). |
| Concurrency scope | Threads in one process against one Postgres. Not a load test. Multi-process and multi-host execution are **untested** (leases and locks live in Postgres, so they should hold, but that's unverified), and there's no worker pool or scheduler. |
| Lease fencing granularity | Fencing stops a superseded worker before its next model call, not mid-turn. It still runs its in-flight turn's read-only tools and saves that checkpoint (CONC-005); only run-state writes are fenced. See [RELIABILITY.md](RELIABILITY.md#known-limitations). |
| Server-side fallback (PLAT-009) | The suite verifies the request asks for fallback and that refusals are handled. The fallback runs inside Anthropic's API and can't be exercised offline. |
| Intermittent hang (unresolved) | During F0, one local full-suite run hung (Postgres idle, process stuck in Python after a test's setup) and could not be reproduced in 7 further API-suite runs and 2 full-suite runs. `faulthandler_timeout = 180` now dumps all thread stacks if it recurs, and CI jobs have `timeout-minutes`. Root cause unknown. During F2 one full local run took 28 minutes (normally 1–3); no test exceeded the 180s stack-dump threshold and an immediate rerun took 2m44s. Also unexplained; it may be host contention, but that isn't verified. |
| Build-time prerendering (fixed in F3) | A signed-in hydration error (React #418) existed since F1: with no session secret at build time, `getSession()` returned early, so Next prerendered the *signed-out* header into the static shell. Earlier browser tests missed it because they never did a full page load while signed in. Fixed (request-time first) and guarded by `npm run check:shell` in CI on a build made without the secret. |
| IPv6 `localhost` stall (fixed) | After Postgres was published on `127.0.0.1` only, the default `localhost` URLs resolved to `::1` first. On Windows + Docker Desktop each new connection then stalled ~15 s before falling back to IPv4. The API opens one connection per worker thread, so concurrent requests hung past the web server's 10 s timeout and pages showed "Can't reach the API". Sequential tests never opened new connections, so nothing caught it. Defaults now use `127.0.0.1`; PLAT-016 guards it, and `npm run check:pages` checks the page-level symptom. |
| CI on GitHub | `actionlint` passes and the job's exact steps pass in Linux containers against a fresh Postgres service. The workflow has **not** run on GitHub itself: nothing is committed or pushed yet. |
