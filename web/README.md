# AgentOps web

Next.js (App Router, TypeScript, Tailwind CSS) dashboard for the AgentOps API. F1 scope:
create a workflow from a business objective and browse recent workflows. Run detail, live
agent timelines, approvals and activation come in later phases.

## How it talks to the backend

```
Browser ──► Next.js server (this app) ──► AgentOps FastAPI (python -m agentops.api) ──► Postgres
            · Server Actions: sign in / sign out / create workflow
            · GET /api/runs: recent workflows (polled by the browser)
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
- `src/lib/server/server.test.ts`: session sealing (tamper/expiry/wrong key), API client error
  mapping, header handling (Node environment).
- `src/app/actions.test.ts`: Server Actions with `next/headers` and `fetch` replaced: cookie
  attributes, Bearer forwarding, allowlisted bodies, 401/429 handling, fail-closed sign-in.
- `src/components/components.test.tsx`: loading/empty/error/success states, mode and cost
  labeling, polling only while runs are active, form behaviour.

Test fixtures live in `src/test/` and are never imported by application code.

## Known limitations

- **Shared client IP.** FastAPI sees every request as coming from this server, so its per-IP limits
  act as global limits. In particular, 10 wrong access codes from *anyone* lock out sign-in for
  everyone for 10 minutes. The fix (forwarding a verified client IP with `AGENTOPS_TRUST_PROXY=1`)
  is a deployment decision and isn't enabled.
- **No Content-Security-Policy yet.** Basic security headers are set; a nonce-based CSP is not.
- **Workflow creation needs JavaScript.** The form submits through a client handler, so React keeps
  your inputs after submission; reading works without JS.
- Run detail, timelines, approval and activation aren't in the UI yet (F2–F3).
