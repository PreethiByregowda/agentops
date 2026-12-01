// Full-page requests against the PRODUCTION build (`next start`), signed out and signed in.
// Run after `next build`: `npm run check:pages`. No browser, database or Python needed: a small stub
// serves the recorded real API responses from src/test/recorded/ with a delay, so the page loaders'
// parallel API calls genuinely overlap (the condition behind the Dec 2026 "Can't reach the API" bug).
//
// Checks: pages render (no false "unreachable"), signed-in pages show the principal from the sealed
// session, genuine API failures show the right error, unknown runs 404, reads carry no credentials,
// and no response leaks the access code, session cookie or secret.
import { spawn } from "node:child_process";
import { createCipheriv, createHash, randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const WEB = join(dirname(fileURLToPath(import.meta.url)), "..");
const SECRET = randomBytes(48).toString("base64url");
const CODE = `ci-${randomBytes(16).toString("hex")}`;          // never sent to the stub on reads
const PRINCIPAL = "access:ci-reviewer";
const DELAY_MS = 150;
const ROUNDS = 3;

const fixture = (name) => JSON.parse(readFileSync(join(WEB, "src/test/recorded", `${name}.json`), "utf8"));
const RUNS = Object.fromEntries(["revise-awaiting-approval", "approve-activated", "cli-failed-no-events"]
  .map((n) => { const f = fixture(n); return [f.detail.run_id, f]; }));
const AWAITING = fixture("revise-awaiting-approval").detail.run_id;
const ACTIVATED = fixture("approve-activated").detail.run_id;
const API_500 = "00000000-0000-4000-8000-000000000500";       // stub answers HTTP 500
const API_DROP = "00000000-0000-4000-8000-000000000999";      // stub drops the connection (network failure)
const MISSING = "00000000-0000-4000-8000-000000000404";       // stub answers 404

const CONFIG = {
  auth_configured: true, live_enabled: false, run_budget_usd: 1, daily_live_cap_usd: 5, daily_live_allocated_usd: 0,
  demo_goal: fixture("revise-awaiting-approval").detail.goal,
  scenarios: { approve: "Approve", policy_block: "Policy block", revise: "Revise" },
};
const SUMMARY_KEYS = ["billed_usd", "created_at", "execution_mode", "goal", "run_id", "simulated", "stage", "status", "updated_at"];

// ------------------------------------------------------------------ stub API
const seen = { requests: 0, withAuthorization: 0, inFlight: 0, maxInFlight: 0 };
const stub = createServer((req, res) => {
  seen.requests++;
  if (req.headers.authorization) seen.withAuthorization++;
  seen.inFlight++; seen.maxInFlight = Math.max(seen.maxInFlight, seen.inFlight);
  const done = () => { seen.inFlight--; };
  const send = (status, body) => setTimeout(() => {
    res.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(body)); done();
  }, DELAY_MS);
  const path = new URL(req.url, "http://stub").pathname;
  const run = path.match(/^\/api\/runs\/([0-9a-f-]{36})(\/timeline)?$/);
  if (path === "/api/health") return send(200, { status: "ok" });
  if (path === "/api/config") return send(200, CONFIG);
  if (path === "/api/runs") return send(200, Object.values(RUNS).map(({ detail }) =>
    Object.fromEntries(SUMMARY_KEYS.map((k) => [k, detail[k]]))));
  if (run) {
    const [, id, timeline] = run;
    if (id === API_DROP) { done(); return req.socket.destroy(); }
    if (id === API_500) return send(500, { detail: "internal error" });
    if (!RUNS[id]) return send(404, { detail: "run not found" });
    return send(200, timeline ? RUNS[id].timeline : RUNS[id].detail);
  }
  return send(404, { detail: "not found" });
});
await new Promise((r) => stub.listen(0, "127.0.0.1", r));
const API_URL = `http://127.0.0.1:${stub.address().port}`;

// ------------------------------------------------------------------ production server
const port = 4100 + Math.floor(Math.random() * 800);
const WEB_URL = `http://127.0.0.1:${port}`;
const serverLog = [];
const next = spawn(process.execPath, [join(WEB, "node_modules/next/dist/bin/next"), "start", "-p", String(port), "-H", "127.0.0.1"], {
  cwd: WEB, env: { ...process.env, AGENTOPS_API_URL: API_URL, AGENTOPS_SESSION_SECRET: SECRET, NEXT_TELEMETRY_DISABLED: "1", NODE_ENV: "production" },
  stdio: ["ignore", "pipe", "pipe"],
});
next.stdout.on("data", (d) => serverLog.push(String(d)));
next.stderr.on("data", (d) => serverLog.push(String(d)));
const stop = () => { try { next.kill(); } catch { /* already gone */ } stub.close(); };
process.on("exit", stop);

for (let i = 0; ; i++) {
  try { await fetch(`${WEB_URL}/api/runs`); break; } catch {
    if (i > 120 || next.exitCode !== null) { console.error("next start did not come up:\n" + serverLog.join("")); process.exit(2); }
    await new Promise((r) => setTimeout(r, 500));
  }
}

// ------------------------------------------------------------------ helpers
// Same format as src/lib/server/session.ts seal(): AES-256-GCM, key = SHA-256(secret), iv|tag|ciphertext.
function sealSession() {
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", createHash("sha256").update(SECRET, "utf8").digest(), iv);
  const body = JSON.stringify({ code: CODE, principal: PRINCIPAL, exp: Math.floor(Date.now() / 1000) + 3600 });
  const ct = Buffer.concat([cipher.update(body, "utf8"), cipher.final()]);
  return Buffer.concat([iv, cipher.getAuthTag(), ct]).toString("base64url");
}
const COOKIE = `agentops_session=${sealSession()}`;
const SECRETS = [CODE, SECRET, COOKIE.split("=")[1]];

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? `  (${detail})` : ""}`); };

async function page(path, { signedIn = false } = {}) {
  const res = await fetch(`${WEB_URL}${path}`, { headers: signedIn ? { cookie: COOKIE } : {}, redirect: "manual" });
  const html = await res.text();
  const leaked = SECRETS.filter((s) => html.includes(s));
  if (leaked.length) check(`no secret in ${path} (${signedIn ? "signed in" : "signed out"})`, false, `${leaked.length} value(s) leaked`);
  return { status: res.status, html };
}
const has = (html, text) => html.includes(text) || html.includes(text.replace(/'/g, "&#x27;"));

// ------------------------------------------------------------------ cases
for (let round = 1; round <= ROUNDS; round++) {
  const tag = `[round ${round}]`;
  let p = await page("/");
  check(`${tag} signed-out dashboard renders the sign-in form`, p.status === 200 && has(p.html, "Access code") &&
    has(p.html, "Public, read-only") && !has(p.html, "Workflow creation unavailable"));

  p = await page("/", { signedIn: true });
  check(`${tag} signed-in dashboard shows the principal and the workflow form`, p.status === 200 &&
    has(p.html, PRINCIPAL) && has(p.html, "Run simulated workflow") && !has(p.html, "Public, read-only") &&
    !has(p.html, "Workflow creation unavailable"));

  p = await page(`/runs/${AWAITING}`);
  check(`${tag} signed-out run page renders read-only`, p.status === 200 && has(p.html, "Execution timeline") &&
    !has(p.html, "couldn't be loaded") && !has(p.html, "Approve as"));

  p = await page(`/runs/${AWAITING}`, { signedIn: true });
  check(`${tag} signed-in run page renders with approval actions for the session principal`, p.status === 200 &&
    has(p.html, "Execution timeline") && has(p.html, `Approve as ${PRINCIPAL}`) && !has(p.html, "couldn't be loaded"));
}

let p = await page(`/runs/${ACTIVATED}`, { signedIn: true });
check("signed-in activated run renders its mock_crm sync", p.status === 200 && has(p.html, "mock_crm") && !has(p.html, "couldn't be loaded"));

p = await page(`/runs/${API_500}`, { signedIn: true });
check("API error (HTTP 500) shows 'returned an error', not 'unreachable'", has(p.html, "This workflow couldn't be loaded") &&
  has(p.html, "The AgentOps API returned an error") && !has(p.html, "Can't reach the AgentOps API"));

p = await page(`/runs/${API_DROP}`, { signedIn: true });
check("network failure shows 'Can't reach the AgentOps API'", has(p.html, "This workflow couldn't be loaded") &&
  has(p.html, "Can't reach the AgentOps API"));

p = await page(`/runs/${MISSING}`);
// notFound() runs inside <Suspense>, after streaming started, so the status stays 200 and Next.js adds
// a noindex tag (documented in next/dist/docs/.../not-found.md). Assert the not-found UI + noindex.
check("unknown run renders the not-found page with noindex", has(p.html, "Workflow not found") &&
  /<meta name="robots" content="noindex"/.test(p.html) && !has(p.html, "couldn't be loaded"));

check("page loads overlapped API requests (parallel loaders exercised)", seen.maxInFlight >= 2, `max in flight ${seen.maxInFlight}`);
check("server-side reads never carried credentials", seen.withAuthorization === 0, `${seen.requests} stub requests`);
const logText = serverLog.join("");
check("no session values in server logs", !SECRETS.some((s) => logText.includes(s)));
check("no unexpected server errors logged", !/⨯|Error:|unhandled/i.test(logText.replace(/^.*(Ready|Starting|Local|Network).*$/gm, "")),
  /⨯|Error:|unhandled/i.test(logText) ? logText.slice(0, 300) : "");

stop();
const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed}/${results.length} production page checks passed`);
process.exit(failed ? 1 : 0);
