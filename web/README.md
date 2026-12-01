# AgentOps web

Next.js (App Router, TypeScript, Tailwind CSS) dashboard for the AgentOps API:
- **Dashboard** (`/`): create a workflow from a business objective; browse recent workflows.
- **Execution view** (`/runs/[id]`): a stage rail (Planner → Data → Campaign → Reviewer → Policy gate →
  Human approval → Activation) above a chronological, expandable timeline of recorded agent activity, with
  each agent's actual output. It polls while the run is active.
- **Governance & activation** (on the execution view): policy-gate results per rule; approve (bound to the
  content hash you reviewed) or reject (reason required); then activation as a separate, explicitly confirmed
  step to `mock_crm` (a mock destination; no external system is contacted), with sync results and the full
  decision / sync / attempt history.

## How it talks to the backend

```
Browser ──► Next.js server (this app) ──► AgentOps FastAPI (python -m agentops.api) ──► Postgres
            · Server Actions: sign in / sign out / create workflow
            · GET /api/runs: recent workflows (polled by the browser)
            · GET /api/runs/[id], /api/runs/[id]/timeline: one run's detail + timeline (polled while active)
```

- **The browser never calls FastAPI and never holds credentials.** On sign-in the access code is
  verified with `GET /api/whoami`, then stored **AES-256-GCM-encrypted** in an `httpOnly`,
  `SameSite=Strict` cookie. Only this server decrypts it, and only to send it to the API as a
  Bearer header.
- **Explicit endpoints only.** There's no generic proxy: the browser can reach exactly the actions
  and the one read route above. Server Actions also get Next.js's built-in origin check against CSRF.
- **Types come from the real API contract.** `src/lib/api/openapi.json` is a snapshot of the
  FastAPI schema; `schema.d.ts` is generated from it. A backend test fails if the snapshot drifts.
- **Simulated vs live is always labeled.** Simulated runs use scripted model replies (fixtures, not
  Claude output) and their costs are marked *synthetic*. Runs created outside the API show
  *Unknown mode* and *unverified* costs. Nothing in the UI is mock data: everything shown comes from
  the API.

## Local development

Prerequisites: Node 24, Python 3.13, Docker (for Postgres).

**1. Backend** (repo root)

```bash
docker compose up -d                                  # Postgres on :5433
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # (bin/ on macOS/Linux)
python -m agentops.api.auth new demo-reviewer         # prints an access code + its env entry
export AGENTOPS_ACCESS_CODES="demo-reviewer=<hash printed above>"
python -m agentops.api                                # ONE worker on http://127.0.0.1:8000
```

Live (real Claude) execution stays off unless you also set `AGENTOPS_LIVE_ENABLED=1` and
`ANTHROPIC_API_KEY`. It costs money and **has not been verified in this project yet**.

**2. Frontend** (`web/`)

```bash
npm ci
cp .env.example .env.local        # then set AGENTOPS_SESSION_SECRET (32+ chars)
npm run dev                       # http://localhost:3000
```

Sign in with the access code from step 1 to create workflows. Browsing works without signing in.

## Scripts

| Command | What it does |
|---|---|
| `npm run dev` / `build` / `start` | Next.js dev server / production build / production server |
| `npm run lint` | ESLint (Next.js core-web-vitals + TypeScript rules) |
| `npm run typecheck` | Route type generation + `tsc --noEmit` |
| `npm test` | Vitest: unit, server-module and component tests (no network, no backend needed) |
| `npm run check:bundle` | After a build: fails if server-only names or secret values appear in browser assets |
| `npm run check:shell` | After a build (made without the session secret): fails if session-dependent content was prerendered into a static shell |
| `npm run check:pages` | After a build: starts `next start` against a stub API (recorded responses, delayed so loaders overlap) and checks full-page loads signed in and out, error pages, credential-free reads and no leaked session values |
| `npm run gen:api` | Regenerate `schema.d.ts` from the OpenAPI snapshot |

Refresh the API contract after an intentional backend change (from the repo root):

```bash
python web/scripts/export-openapi.py && (cd web && npm run gen:api)
```

### ESLint 10 and the `overrides` in package.json

`eslint-config-next` supports ESLint 10 from 16.4.0 (see `node_modules/next/dist/docs/01-app/03-api-reference/05-config/03-eslint.md`),
but three plugins it bundles (`eslint-plugin-react` 7.37.5, `eslint-plugin-import` 2.32.0,
`eslint-plugin-jsx-a11y` 6.10.2) haven't listed ESLint 10 in their peer dependencies yet. The scoped
`overrides` tell npm to satisfy just those three plugins' `eslint` peer with the project's own ESLint,
which removes the `ERESOLVE overriding peer dependency` warnings without affecting anything else.
On upgrade, the resolved rule set was identical to ESLint 9 (86 enabled rules) and each plugin's rules
were confirmed to still fire. Remove an override once that plugin declares ESLint 10 support.

## Tests

- `src/lib/*.test.ts`: formatting, status mapping, form validation and allowlisting.
- `scripts/check-prod-pages.mjs` (`npm run check:pages`): full-page requests to the production build; see Scripts.
- `src/lib/server/server.test.ts`: session sealing (tamper/expiry/wrong key), API client error
  mapping, header handling (Node environment).
- `src/app/actions.test.ts`: Server Actions with `next/headers` and `fetch` replaced: cookie
  attributes, Bearer forwarding, allowlisted bodies, 401/429 handling, fail-closed sign-in.
- `src/components/components.test.tsx`: loading/empty/error/success states, mode and cost
  labeling, polling only while runs are active, form behaviour.

Test fixtures live in `src/test/` and are never imported by application code.

## How the execution view stays honest

- Shows only what the API recorded. A run with no recorded events shows "No recorded activity";
  nothing is reconstructed.
- Agent and stage states are derived from data (outputs present, recorded activity, in-flight calls, run
  status). Section start times are **estimated** (first model call's completion time minus its latency)
  and labelled as estimates.
- Simulated model calls read "Scripted model reply" and never name a Claude model; costs are synthetic.
- Expanded details render allowlisted fields only (tokens, latency, SQL, aggregate tool results, policy
  denials, retry info). Unknown fields are ignored; the API redacts emails and phone numbers.
- Human approval is shown as a mandatory gate; activation stays "locked" until a person approves.

## Known limitations

- **Shared client IP.** FastAPI sees every request as coming from this server, so its per-IP limits
  act as global limits. In particular, 10 wrong access codes from *anyone* lock out sign-in for
  everyone for 10 minutes. The fix (forwarding a verified client IP with `AGENTOPS_TRUST_PROXY=1`)
  is a deployment decision and isn't enabled.
- **Polling shares that same limit.** Watching an active run polls 2 endpoints every 2s (60 reads/min), and
  the dashboard list polls while runs are active. FastAPI's 120 reads/min per IP is therefore shared by *all*
  viewers, so about two simultaneous viewers of active runs can hit it. The UI then shows "Reconnecting" and
  backs off; it doesn't fail. Same fix as above (verified client IP); limits were not loosened.
- **No Content-Security-Policy yet.** Basic security headers are set; a nonce-based CSP is not.
- **Workflow creation needs JavaScript.** The form submits through a client handler, so React keeps
  your inputs after submission; reading works without JS.
- **No separation of duties** (demo limitation): the same signed-in principal can approve and activate.
- **Request-time rendering matters.** Anything rendered before a request-time API (`cookies()`, `connection()`)
  can be prerendered into the static shell at build time. Session-dependent code must call `connection()`
  first; `check:shell` guards this.
- **Don't swallow framework errors from `fetch`.** Under Cache Components a `no-store` fetch can reject with a
  Next.js control-flow error (for example when a prerender completes while it is pending). The API client
  re-throws those with `unstable_rethrow` and only reports genuine network failures and timeouts as "unreachable".
- Agent narration only appears when a model emits text between tool calls; scripted (simulated) replies never do.
