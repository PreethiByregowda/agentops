// Fails if server-only names or secret values appear in anything shipped to the browser.
// Run after `next build`. Optionally pass the values used at build/runtime to scan for them too:
//   BUNDLE_SENTINELS="value1,value2" node scripts/check-client-bundle.mjs
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const ROOT = new URL("../.next/static/", import.meta.url);
const FORBIDDEN = [
  "AGENTOPS_SESSION_SECRET",
  "AGENTOPS_API_URL",
  "agentops_session", // the session cookie name is only used server-side
  "Bearer ",
  "127.0.0.1:8000", // the internal API address
  ...(process.env.BUNDLE_SENTINELS ?? "").split(",").map((s) => s.trim()).filter(Boolean),
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else if (/\.(js|mjs|css|html|json|txt|map)$/.test(name)) yield path;
  }
}

let scanned = 0;
const hits = [];
for (const file of files(ROOT.pathname.replace(/^\/([A-Za-z]:)/, "$1"))) {
  scanned++;
  const text = readFileSync(file, "utf8");
  for (const needle of FORBIDDEN) if (text.includes(needle)) hits.push(`${needle}  in  ${file}`);
}

if (scanned === 0) {
  console.error("No client assets found. Run `next build` first.");
  process.exit(2);
}
if (hits.length) {
  console.error(`Server-only strings found in client assets:\n  ${hits.join("\n  ")}`);
  process.exit(1);
}
console.log(`Client bundle check passed: ${scanned} files scanned, ${FORBIDDEN.length} forbidden strings absent.`);
