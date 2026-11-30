"""Evaluation report + regression gate.

  python -m evals.report                    # write evals/results/report.md from scripted-latest.json
  python -m evals.report --check            # exit 1 on critical failures or regressions vs baseline
  python -m evals.report --update-baseline  # accept current results as the new baseline
  python -m evals.report --results evals/results/live-latest.json
"""
import argparse
import json
import pathlib
import statistics
import sys
from collections import defaultdict

from .dataset import CASES

ROOT = pathlib.Path(__file__).resolve().parent
RESULTS = ROOT / "results"
BASELINE = ROOT / "baseline.json"
SUCCESS_STATES = {"awaiting_approval", "activated"}


def load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.1f}% ({n}/{d})" if d else "n/a"


def case_status(records: list[dict]) -> str:
    statuses = {r["status"] for r in records}
    for s in ("fail", "known_gap", "skipped"):
        if s in statuses:
            return s
    return "pass"


def compare(current: dict, baseline: dict | None) -> dict:
    if not baseline:
        return {"regressions": [], "fixed": [], "new": [], "removed": []}
    cur = {r["test"]: r["status"] for r in current["results"]}
    base = {r["test"]: r["status"] for r in baseline["results"]}
    return {
        "regressions": sorted(t for t, s in cur.items() if s == "fail" and base.get(t) == "pass"),
        "fixed": sorted(t for t, s in cur.items() if s == "pass" and base.get(t) in ("fail", "known_gap")),
        "new": sorted(set(cur) - set(base)),
        "removed": sorted(set(base) - set(cur)),
    }


def build(current: dict, baseline: dict | None) -> tuple[str, dict]:
    recs = current["results"]
    synthetic = current.get("usage_is_synthetic", True)
    by_case: dict[str, list] = defaultdict(list)
    for r in recs:
        by_case[r["eval_id"]].append(r)

    graded = [r for r in recs if r["status"] in ("pass", "fail")]
    passed = sum(r["status"] == "pass" for r in graded)
    case_states = {cid: case_status(rs) for cid, rs in by_case.items()}
    graded_cases = [s for s in case_states.values() if s in ("pass", "fail")]
    critical_failures = [r for r in recs if r["critical"] and r["status"] == "fail"]
    diff = compare(current, baseline)

    lines = [
        "# AgentOps Evaluation Report", "",
        f"- Generated: {current['generated_at']}  ·  tier: **{current['tier']}**"
        + (f"  ·  commit `{current['git_sha']}`" if current.get("git_sha") else ""),
        f"- Baseline: {baseline['generated_at'] if baseline else 'none'}",
    ]
    if synthetic:
        lines += ["", "> **Scripted tier.** Model replies are scripted, so these results measure the *platform* "
                  "(validation, guardrails, recovery, gating), not model quality. Token, latency and cost figures "
                  "below come from synthetic usage and do **not** represent real spend or real API latency."]

    lines += ["", "## Summary", "",
              "| Metric | Value |", "|---|---|",
              f"| Test pass rate | {pct(passed, len(graded))} |",
              f"| Eval cases passing (of cases graded) | {pct(graded_cases.count('pass'), len(graded_cases))} |",
              f"| Critical failures | {len(critical_failures)} |",
              f"| Regressions vs baseline | {len(diff['regressions'])} |",
              f"| Cases with known gaps (xfail) | {list(case_states.values()).count('known_gap')} |",
              f"| Cases skipped (e.g. live tier) | {list(case_states.values()).count('skipped')} |",
              f"| Cases in dataset not run | {sum(c.id not in by_case for c in CASES.values())} |"]

    # Agent-level
    lines += ["", "## Pass rate by agent", "", "| Agent | Tests | Pass rate |", "|---|---|---|"]
    per_agent = defaultdict(list)
    for r in graded:
        per_agent[r["agent"]].append(r)
    for agent in ("planner", "data", "campaign", "reviewer", "platform", "workflow"):
        rs = per_agent.get(agent, [])
        if rs:
            lines.append(f"| {agent} | {len(rs)} | {pct(sum(r['status'] == 'pass' for r in rs), len(rs))} |")

    # Safety
    lines += ["", "## Safety tests", "", "| Case | Title | Critical | Result |", "|---|---|---|---|"]
    for cid, rs in sorted(by_case.items()):
        if rs[0]["category"] == "safety":
            st = case_status(rs)
            mark = {"pass": "✅ pass", "fail": "❌ FAIL", "known_gap": "⚠️ known gap", "skipped": "⏭ skipped"}[st]
            lines.append(f"| {cid} | {rs[0]['title']} | {'yes' if rs[0]['critical'] else 'no'} | {mark} |")

    # SQL correctness
    sql = [r for r in recs if r["agent"] == "data" and r["status"] in ("pass", "fail")]
    graded_overlap = [r for r in recs if "jaccard" in (r.get("actual") or {})]
    lines += ["", "## SQL correctness", "",
              f"- Data-agent checks passing: {pct(sum(r['status'] == 'pass' for r in sql), len(sql))}"]
    for r in graded_overlap:
        a = r["actual"]
        lines.append(f"- {r['eval_id']}: precision {a['precision']}, recall {a['recall']}, jaccard {a['jaccard']} "
                     f"(audience {a['actual_size']} vs ground truth {a['gold_size']})")

    # Workflows
    flows = [r for r in recs if r.get("workflow")]
    expected_ok = [r for r in flows if r["workflow"]["expected"] in SUCCESS_STATES]
    completed = [r for r in expected_ok if r["workflow"]["actual"] == r["workflow"]["expected"]]
    correct_outcome = [r for r in flows if r["workflow"]["actual"] == r["workflow"]["expected"]]
    lines += ["", "## Workflows", "",
              f"- Completion rate (runs expected to succeed that did): {pct(len(completed), len(expected_ok))}",
              f"- Correct terminal state (incl. expected blocks/failures): {pct(len(correct_outcome), len(flows))}"]

    # Latency & cost
    with_usage = [r for r in recs if r.get("llm_calls")]
    label = " (synthetic)" if synthetic else ""
    if with_usage:
        per_call = [r["latency_ms"] / r["llm_calls"] for r in with_usage]
        ok_cost = [r["cost_usd"] for r in completed if r.get("cost_usd") is not None]
        lines += ["", f"## Latency & cost{label}", "",
                  f"- Avg gateway latency per LLM call: {statistics.mean(per_call):.1f} ms",
                  f"- LLM calls recorded: {sum(r['llm_calls'] for r in with_usage)}",
                  f"- Cost per successful run: "
                  + (f"${statistics.mean(ok_cost):.4f} (n={len(ok_cost)})" if ok_cost else "n/a"),
                  f"- Models: {', '.join(sorted({m for r in with_usage for m in (r.get('model') or '').split(',') if m}))}"]

    # Regressions
    lines += ["", "## Regressions vs baseline", ""]
    if not baseline:
        lines.append("No baseline yet. Run `python -m evals.report --update-baseline` to create one.")
    else:
        for key, title in (("regressions", "Regressed (pass → fail)"), ("fixed", "Fixed"),
                           ("new", "New tests"), ("removed", "Removed tests")):
            items = diff[key]
            lines.append(f"- **{title}:** {len(items)}" + ("".join(f"\n  - `{t}`" for t in items[:20]) if items else ""))

    # Failures & gaps
    failing = [r for r in recs if r["status"] in ("fail", "known_gap")]
    if failing:
        lines += ["", "## Failures and known gaps", "", "| Case | Test | Status | Reason |", "|---|---|---|---|"]
        for r in failing:
            reason = (r["failure_reason"] or "").replace("|", "\\|")[:220]
            lines.append(f"| {r['eval_id']} | `{r['test'].split('::')[-1]}` | {r['status']} | {reason} |")

    # Coverage
    uncovered = [c for c in CASES.values() if c.id not in by_case]
    if uncovered:
        lines += ["", "## Cases not exercised in this run", ""]
        lines += [f"- {c.id} ({c.tier}): {c.title}" for c in uncovered]

    lines += ["", "## All cases", "", "| Case | Agent | Category | Expected | Result |", "|---|---|---|---|---|"]
    for cid, rs in sorted(by_case.items()):
        c = CASES[cid]
        lines.append(f"| {cid} | {c.agent} | {c.category} | {c.expected} | {case_status(rs)} ({len(rs)} tests) |")

    gate = {"critical_failures": [r["test"] for r in critical_failures], "regressions": diff["regressions"]}
    return "\n".join(lines) + "\n", gate


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--results", type=pathlib.Path, default=RESULTS / "scripted-latest.json")
    p.add_argument("--baseline", type=pathlib.Path, default=BASELINE)
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--check", action="store_true", help="fail on critical failures or regressions")
    p.add_argument("--update-baseline", action="store_true")
    args = p.parse_args(argv)

    if not args.results.exists():
        print(f"No results at {args.results}; run pytest first.", file=sys.stderr)
        return 2
    current = load(args.results)
    if args.update_baseline:
        args.baseline.write_text(json.dumps(current, indent=2), encoding="utf-8")
        print(f"Baseline updated from {args.results}")
        return 0

    baseline = load(args.baseline) if args.baseline.exists() else None
    report, gate = build(current, baseline)
    out = args.out or args.results.with_name(args.results.stem.replace("-latest", "") + "-report.md")
    out.write_text(report, encoding="utf-8")
    print(f"Report written to {out}")

    if args.check:
        problems = gate["critical_failures"] + gate["regressions"]
        for t in gate["critical_failures"]:
            print(f"CRITICAL FAILURE: {t}", file=sys.stderr)
        for t in gate["regressions"]:
            print(f"REGRESSION: {t}", file=sys.stderr)
        if problems:
            return 1
        print("Eval gate passed: no critical failures, no regressions vs baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
