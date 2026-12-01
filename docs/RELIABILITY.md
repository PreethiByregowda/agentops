# AgentOps reliability

## Budget reservation

Every model attempt reserves its **worst-case cost** before the request is sent, so the
platform can't authorize a call it can't pay for (BUD-001…007, CONC-008).

```
reserve (row-locked) ──► send ──► settle actual cost        (success / refusal: billed)
                               └► release                   (HTTP error: not billed)
                               └► keep as "unknown"         (timeout / connection: may be billed)
```

- **Worst case** = an input-token upper bound × the highest input price (at the 1.25× cache-write rate),
  plus granted `max_tokens` × the highest output price, across every model in the pricing table, because
  server-side fallback lets the API choose the serving model.
- **Input bound** = UTF-8 bytes of the serialized system prompt, messages and tools, plus 2,000 tokens of
  overhead (a token encodes at least one byte).
- **Output limit**: `max_tokens` is capped at `MAX_OUTPUT_TOKENS` (16,000). If the remaining budget can't
  cover it, `max_tokens` is **lowered to fit**; below `MIN_OUTPUT_TOKENS` (1,024) the call is refused and
  nothing is sent.
- **Atomicity**: the reservation locks the run row, then reads committed spend (settled actuals, open
  reservations and unknown attempts) **after** acquiring the lock. Concurrent calls on one run serialize
  there and can never jointly exceed the budget (BUD-002: 10 concurrent calls, room for 3, so 3 sent and 7 refused).
- **Reconciliation**: on success the row is settled to the billed cost and the unused remainder is
  released. An actual cost above the reservation is flagged `overrun` and counted in full, which blocks
  further calls once the budget is consumed (BUD-006).
- **Reporting**: `llm_calls.cost_usd` is billed cost (one row per response). The ledger additionally holds
  `unknown` amounts, which the CLI shows as "possibly-billed timeouts". Neither double-counts the other.

## Retries

The gateway owns retries (`max_retries=0` on the SDK), so every attempt is visible and accounted for.

| Category | Trigger | Retried | Budget |
|---|---|---|---|
| `rate_limit` | 429 | yes | released |
| `overloaded` | 529 | yes | released |
| `server_error` | 5xx, 409 | yes | released |
| `timeout` | client timeout, 408 | yes | kept (`unknown`) |
| `connection` | connect/reset errors | yes | kept (`unknown`) |
| `client_error` | other 4xx | no | released |
| `refusal` | `stop_reason: refusal` (HTTP 200) | **no**: final. Server-side fallback has already run | settled (billed) |

- Delay: `retry-after-ms` / `retry-after` if present (capped at 30s), otherwise `0.5s × 2^(n-1)` with
  20% jitter. `MAX_ATTEMPTS=3`.
- `llm_attempts` records the attempt number, category, HTTP status, delay, `will_retry`, provider,
  requested model, latency and request ID. Tokens and cost live **only** in `llm_calls`, which records
  how many attempts the call took (RETRY-001).

## Recovery

- **Checkpoints**: each agent turn's full transcript is saved, so a run resumes at the first incomplete
  stage and, within it, at the agent's last completed turn. Completed stages are never re-run (PLAT-007).
- **API outages**: after retries are exhausted the run is marked `failed`, and it stays resumable (PLAT-015).
- **Runaway agents**: `max_tokens` stops and `MAX_AGENT_TURNS` (12) fail cleanly (PLAT-012).

## Concurrency

| Mechanism | Guarantees | Tests |
|---|---|---|
| **Execution lease** on `runs` (claimed atomically, `LEASE_SECONDS`=900) | One worker executes a run at a time; an expired lease (crashed worker) can be taken over | CONC-004, CONC-005 |
| **Fencing**: every write to the run row (stage output, status, errors) and a heartbeat before every model call require the lease | A worker whose lease was taken over stops before its next model request and never writes stage output, changes run status, marks the run failed or releases another worker's lease. It does finish its **in-flight turn** (see limitations) | CONC-005 |
| **Run-row lock** in `decide()` / `activate()` | One decision per run; one activation per run; approval hash checked inside the lock | CONC-002, CONC-006, CONC-007 |
| **Advisory lock** per (audience, destination) | Syncs of the same audience from different runs serialize, so diffs stay consistent | CONC-003 |
| Per-thread DB connections | Concurrent workflows never share a session or transaction | CONC-001, PLAT-011 |

Activation is **atomic**: membership changes, the sync row and the success audit record commit together or
not at all. An unexpected failure rolls everything back and is audited as a `failed` attempt; retrying is safe
(API-025, which injects a failure *after* membership rows are written). Duplicate and concurrent activations are
refused and audited (API-026, CONC-002).

Activation is **idempotent**: membership is a diff (re-running a sync after a crash adds 0), inserts are
`ON CONFLICT DO NOTHING`, and an already-activated run refuses a second activation (PLAT-006).

## Known limitations

- **Lease duration** must exceed the longest single model call. A call taking longer than 15 minutes
  would let another worker take over the run (fencing then stops the original worker, but one model call
  is duplicated). Streaming plus lease renewal during the call isn't built.
- **Fencing is per turn, not per write.** A superseded worker finishes the turn it already started: it runs
  that response's (read-only) tool calls and saves that turn's checkpoint before its next heartbeat stops
  it. Verified in CONC-005: after takeover it ran `describe_schema` and saved `data` turn 0. Checkpoint,
  tool-call and LLM-call rows are not lease-fenced; checkpoints use `ON CONFLICT DO NOTHING`, so if the new
  owner writes the same turn, the first writer's transcript wins. Agents have no write tools, and every
  write to run state is fenced, so this can't change run state or activate anything. But the new owner may
  resume from a transcript the old worker produced, and that turn's cost is billed once to each worker.
- **Single lease owner per run, not a scheduler.** Nothing distributes work across hosts. Leases make it
  safe for several workers to *try* the same run; picking up queued runs is still manual (`resume`).
- **A worker killed without cleanup** leaves its lease in place for up to `LEASE_SECONDS` before the run can be resumed.
- **Timeout accounting is conservative**: there is no reconciliation of `unknown` attempts against
  Anthropic's usage data yet.
- **Budget bound assumptions** (bytes ≥ tokens, a 2,000-token overhead, single-model billing) are
  documented in [EVALS.md](EVALS.md#known-gaps-and-limitations-current). Violations are detected as overruns,
  not prevented.
- **Multi-host**: tested only with threads in one process against one Postgres instance. Leases and row
  locks are database-level, so they should hold across processes and hosts, but that has **not been
  tested**. There's no load testing, no multi-host worker pool, and the per-thread connections aren't pooled.
