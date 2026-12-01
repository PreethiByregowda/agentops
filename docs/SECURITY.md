# AgentOps security model

## Threat model

The model is treated as **untrusted**. It may be wrong, manipulated by hostile goal text,
or simply creative with SQL. Every safety property must hold **even if an agent does the
worst thing its tools allow**. Evals simulate exactly that with a scripted "compromised"
agent (PLAT-014, DATA-009, SQLSEC-*).

| Asset | Protection |
|---|---|
| Customer contact data (PII) | Masked before results reach the model; checked on the exact request payloads (PLAT-001) |
| Platform state (runs, costs, approvals) | Not reachable from agent SQL by any route (SQLSEC-004) |
| Warehouse data integrity | No write path from agents (DATA-009/010, SQLSEC-003) |
| Consent / unsubscribe compliance | Deterministic policy gate, independent of the reviewer agent (REV-002) |
| What gets activated | Only content a human approved, byte-for-byte (PLAT-005, CONC-007) |
| Spend | Budget reservation before every request (see RELIABILITY.md) |

## SQL: two independent layers

**Layer 1: static policy (`tools.check_sql`).** Fast and explainable, and every denial is audited in
`tool_calls.denied_by`. A minimal Postgres-aware lexer first strips comments (including nested
block comments), blanks string literals (standard, `E''` with backslash escapes, dollar-quoted),
unquotes identifiers and normalizes `a . b` to `a.b`. Then:

- exactly one statement, starting with `SELECT`/`WITH`
- no write/DDL/transaction/session keywords (`insert`, `update`, `delete`, `merge`, `into`, `set`, `commit`, …)
- no dangerous functions: `pg_*`, `lo_*`, `dblink*`, `set_config`, `current_setting`, `*_to_xml`, `query_to_*`, `version()`
- no restricted schemas or catalog relations: `platform.`, `pg_catalog.`, `information_schema`, `public.`, any `pg_*` name
- anything the lexer can't tokenize unambiguously (unterminated literal/comment, `U&` escapes) is rejected

Getting the lexing right matters in both directions. `E'\'; DELETE …'` is one literal, so it's
allowed and harmless. `'a\'; DELETE …'` ends early under `standard_conforming_strings`, so it's
denied. Both cases are tested (SQLSEC-001/002).

**Layer 2: the database boundary (`tools.agent_query`).** This is the real security boundary, and it
holds with layer 1 bypassed entirely:

- role `agent_readonly`: `SELECT` on `warehouse` only, no `platform` usage, not superuser, no
  memberships; role defaults `default_transaction_read_only=on`, `statement_timeout=5s`
  (audited by SQLSEC-008 so privileges can't quietly widen)
- every query runs in `SET TRANSACTION READ ONLY` + `SET LOCAL statement_timeout`, inside a
  transaction that is **always rolled back**, so session changes such as
  `set_config('statement_timeout','0',false)` cannot outlive the query (SQLSEC-005)
- executed as a **single prepared statement**, so the protocol rejects multi-statement strings
  (SQLSEC-006)
- a statement that leaves the connection in a non-idle protocol state (e.g. `COPY … TO STDOUT`)
  causes the connection to be discarded, so it can't poison later queries (SQLSEC-009)

Phase 2.2 findings fixed here:

| Before | Now |
|---|---|
| Quoted or commented schema names (`"platform"."runs"`, `platform/**/.runs`) passed the static check | Denied by the static policy and the DB role |
| Catalog reads (`pg_tables`, `pg_stat_activity`) passed both layers | Denied by the static policy (DB-layer residual: metadata only, see below) |
| `set_config(...)` passed both layers and persisted on the pooled connection | Denied statically; rolled back at the DB layer |
| A failed `COPY` left the worker's connection unusable | Connection discarded and recreated |
| Valid SQL with `;` or keywords inside strings, or leading comments, was rejected | Allowed |

## PII

- Query results mask `email` and `phone` before they're returned to the model.
- The campaign profile tool returns aggregates only.
- Campaign copy is rejected if it contains an email address or a phone-like pattern, or any merge
  tag other than `{{first_name}}`. The detector is tested for false positives on dates, prices
  and order numbers (CAMP-007).

## Approvals and activation

- **Approvals bind to reviewed content.** `approve` must carry the hash of the content the reviewer saw; it is
  checked inside the run-row lock (API-022). Activation re-checks the latest approval's hash against the current
  content inside the same lock, and is refused after a rejection, without an approval, or on any mismatch
  (API-028, including direct database tampering of the run status).
- **Identity is never taken from input.** `decided_by`, `syncs.activated_by` and `activation_attempts.attempted_by`
  all come from the authenticated principal (API-004, API-027).
- **Durable, append-only audit.** Decisions, syncs and every activation attempt (succeeded/refused/failed) are
  written by the orchestrator in the database, and triggers reject `UPDATE`/`DELETE` on those tables (API-024).
  This is application-level protection: it stops application code and ordinary SQL from rewriting history.
  It does not cover `TRUNCATE` (left open for the test harness), and a superuser or table owner can disable the
  triggers. See *Platform database role* under residual risks.

- Agents have **no write tools**. Activation is a platform stage that runs only after a
  human decision.
- An approval records a SHA-256 of the audience SQL and the campaign. Activation recomputes it
  **inside the run-row lock**, so an edit that commits while activation waits is still caught
  (CONC-007), and the run returns to `awaiting_approval`.
- Concurrent approve/reject requests serialize on the run row; exactly one is recorded (CONC-006).

## HTTP API

See [API.md](API.md). In short:

- **Reads are public; every mutation needs an access code.** Codes are stored as SHA-256 hashes and compared in constant time. No codes configured means mutations fail closed (`503`).
- **Identity, not input, is recorded.** `created_by` and `decided_by` come from the authenticated principal; request bodies reject unknown fields, so `decided_by` can't be supplied (API-004).
- **Contact details redacted in responses.** Model-authored text (SQL, plans, error text echoed by the database) can't contain *masked* columns, but could contain a literal email or phone; all response strings pass through email/phone redaction (API-021).
- **Allowlisted responses.** No warehouse rows (even masked `run_sql` previews are reduced to a row count), transcripts, prompts, codes, hashes, lease owners or raw ledger rows (API-005, mutation-tested).
- **Spend:** live execution is off unless explicitly enabled; a global daily cap is enforced atomically on top of per-run budgets (API-009); per-IP rate limits and an auth-failure lockout (API-010).
- **Modes can't be forged:** `execution_mode` is set once by the API and a DB trigger makes it immutable (API-011).

## Web frontend (`web/`)

- **Credentials never reach the browser.** The access code is verified via `/api/whoami`, then sealed with AES-256-GCM into an `httpOnly`, `SameSite=Strict` cookie that only the Next.js server can decrypt. No `NEXT_PUBLIC_` variables exist; a CI step builds with sentinel secret values and fails if any server-only name or value appears in browser assets.
- **No generic proxy.** The browser can reach three Server Actions (sign in, sign out, create) and one read route (`GET /api/runs`). Server Actions get Next.js's origin check; a forged cross-origin call was verified to be rejected, and a sessionless same-origin call is refused by the action itself.
- **Run reads are id-validated.** The run page and its two polling routes (`GET /api/runs/[id]`, `/timeline`) accept only UUIDs before anything reaches FastAPI (no path traversal), attach no credentials, and never forward upstream error bodies. Expanded timeline details render only allowlisted fields and aggregate tool outputs; unknown detail keys are ignored.
- **Requests are allowlisted** before they're forwarded (`mode`, `scenario` or `goal` only). The API validates them again.
- **Sign-in fails closed** without `AGENTOPS_SESSION_SECRET` (≥32 chars). Model-authored text is rendered as plain React text (no `dangerouslySetInnerHTML`).

## Secrets

- The Anthropic API key is read from the environment (`ANTHROPIC_API_KEY`) and is never written
  to the repo, `.env.example`, logs or the database. `.env` and `.env.*` are git-ignored, and CI
  reads the key from a repository secret, only in the manual live job.
- The repository contains **local-only** database credentials (`agentops/agentops`,
  `agent_readonly/agent_readonly`) for the Docker and CI Postgres. They are not secrets, but they
  must not be reused for any real deployment.

## Residual risks (not fixed)

| Risk | Notes / mitigation path |
|---|---|
| Catalog metadata readable at the DB layer | Any Postgres role can read `pg_catalog` (object names, and `pg_stat_activity` rows for sessions of the *same* role). The static policy blocks this; no platform **rows** are reachable. Mitigation: per-tenant roles, and revoking `pg_stat_activity` visibility in a managed deployment. |
| Denylist, not a parser | The static policy is a denylist over normalized text. It's the explainable first line, not the boundary; anything it misses must still get past layer 2. |
| Resource exhaustion inside 5s | A query can still use CPU or memory for up to the timeout. No per-tenant rate limits yet. |
| Prompt injection via data | Warehouse values (e.g. a customer's first name) flow into the model's context. They can't widen permissions (layer 2), but they could steer an agent's output; the deterministic gates bound the impact. |
| API limits are per process | Rate-limit counters live in memory (reset on restart, not shared across processes). Fine for the single-worker deployment; a shared store is needed beyond that. |
| Public identity names | Access-code names appear in public run data (`created_by`, `decided_by`); use role-like names. |
| Model text in responses | Model-authored text is returned verbatim. It can't contain masked contact details, but could repeat unmasked columns it saw (e.g. first names). Clients must render it as plain text. |
| Shared client IP behind the web server | FastAPI sees all browser traffic as the Next.js server's IP, so per-IP limits become global. In particular, 10 wrong codes from anyone lock out sign-in for everyone for 10 minutes. Fix: forward a verified client IP and enable `AGENTOPS_TRUST_PROXY` (deployment decision; not enabled). |
| No Content-Security-Policy | The web app sets basic security headers but no nonce-based CSP yet. |
| No separation of duties | One principal can create, approve and activate the same run (a deliberate demo choice: there is one demo access code). A production deployment should require a different approver and/or activator. |
| Platform database role | The application connects as the local development superuser (`agentops`, the Docker `POSTGRES_USER`), which owns the platform tables. Audit triggers therefore protect against application-level changes, not against that role: it can `TRUNCATE` the audit tables (not covered by the triggers) or disable the triggers. Mitigation path: a dedicated non-superuser application role with only `INSERT`/`SELECT` on audit tables, separate from the migration/owner role. |
| Audit durability needs the database | A failed activation is audited after its rollback; if the database itself is unreachable, that audit write can fail too (logged, never masking the original error). |
| Single tenant | One `agent_readonly` role for everything. Multi-tenant isolation (RLS or per-tenant roles) isn't built. |
