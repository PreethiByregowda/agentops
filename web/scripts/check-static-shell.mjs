// Fails if per-request session state was baked into a prerendered static shell.
// Run after `next build` (ideally WITHOUT AGENTOPS_SESSION_SECRET set, the case that once leaked).
//
// Background: under Cache Components, anything rendered before a request-time API call is
// prerendered at build time. getSession() once returned early when no secret was configured, so the
// signed-out header became part of the shell and mismatched signed-in requests (React error #418).
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const ROOT = new URL("../.next/server/app/", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const SESSION_TEXT = ["Public, read-only", "Signed in as", "Sign in with an access code", "access:"];

function* html(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* html(path);
    else if (name.endsWith(".html")) yield path;
  }
}

let scanned = 0;
const hits = [];
for (const file of html(ROOT)) {
  scanned++;
  const text = readFileSync(file, "utf8");
  for (const needle of SESSION_TEXT) if (text.includes(needle)) hits.push(`${needle}  in  ${file}`);
}
if (scanned === 0) {
  console.error("No prerendered HTML found. Run `next build` first.");
  process.exit(2);
}
if (hits.length) {
  console.error(`Session-dependent content was prerendered into a static shell:\n  ${hits.join("\n  ")}`);
  process.exit(1);
}
console.log(`Static shell check passed: ${scanned} prerendered pages contain no session-dependent content.`);
