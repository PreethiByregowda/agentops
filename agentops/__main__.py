"""AgentOps CLI.

  python -m agentops run "Win back customers who stopped ordering but still open our emails"
  python -m agentops resume <run_id>
  python -m agentops approve <run_id> --by preethi
  python -m agentops activate <run_id>
  python -m agentops show <run_id>
  python -m agentops runs
"""
import argparse
import json
import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import db, orchestrator
from .gateway import committed_spend

console = Console()

STYLE = {
    "planner": "cyan", "data": "green", "campaign": "magenta", "reviewer": "yellow",
    "platform": "bright_black", "activation": "blue",
}
ICON = {"tool": "→", "think": "·", "denied": "⛔", "error": "✗", "resume": "↻", "skip": "↻",
        "verdict": "⚖", "info": "•"}


def emit(agent: str, kind: str, message: str) -> None:
    base = agent.split(".")[0]
    color = "red" if kind in ("denied", "error") else STYLE.get(base, "white")
    body = message if kind != "think" else (message[:300] + ("…" if len(message) > 300 else ""))
    line = Text()
    line.append(f"{agent:>11} ", style=color)
    line.append(f"{ICON.get(kind, '•')} ")
    line.append(body, style="dim" if kind == "think" else "")  # plain text: no markup injection
    console.print(line, highlight=False)


def summary(run_id: str) -> None:
    run = orchestrator.get_run(run_id)
    cost = db.q("""SELECT agent, count(*) AS calls, sum(input_tokens) AS input, sum(output_tokens) AS output,
                          sum(cache_read_tokens) AS cached, sum(cost_usd) AS cost, sum(latency_ms) AS ms
                   FROM platform.llm_calls WHERE run_id = %s GROUP BY agent ORDER BY min(id)""", (run_id,))
    tools_ = db.q1("""SELECT count(*) AS n, count(*) FILTER (WHERE is_error) AS errors,
                             count(*) FILTER (WHERE denied_by IS NOT NULL) AS denied
                      FROM platform.tool_calls WHERE run_id = %s""", (run_id,))

    t = Table(title="Cost & latency by agent", show_edge=False)
    for col in ("agent", "LLM calls", "input tok", "cached tok", "output tok", "cost", "latency"):
        t.add_column(col, justify="right" if col != "agent" else "left")
    total_cost = total_ms = 0
    for r in cost:
        total_cost += r["cost"]
        total_ms += r["ms"]
        t.add_row(r["agent"], str(r["calls"]), f"{r['input']:,}", f"{r['cached']:,}", f"{r['output']:,}",
                  f"${r['cost']:.4f}", f"{r['ms'] / 1000:.1f}s")
    t.add_row("[b]total[/]", "", "", "", "", f"[b]${total_cost:.4f}[/]", f"[b]{total_ms / 1000:.1f}s[/]")
    console.print(t)
    console.print(f"tool calls: {tools_['n']}  errors (self-corrected): {tools_['errors']}  "
                  f"guardrail denials: {tools_['denied']}  budget: ${run['budget_usd']}")
    ledger = db.q1("""SELECT coalesce(sum(reserved_usd) FILTER (WHERE status = 'unknown'), 0) AS unverified,
                             count(*) FILTER (WHERE overrun) AS overruns
                      FROM platform.budget_reservations WHERE run_id = %s""", (run_id,))
    retries = db.q("""SELECT failure_category, count(*) AS n FROM platform.llm_attempts
                      WHERE run_id = %s AND outcome <> 'success' GROUP BY 1 ORDER BY 2 DESC""", (run_id,))
    console.print(f"budget committed: ${committed_spend(run_id):.4f} "
                  f"(incl. ${ledger['unverified']:.4f} possibly-billed timeouts)  overruns: {ledger['overruns']}  "
                  f"failed attempts: " + (", ".join(f"{r['failure_category']}={r['n']}" for r in retries) or "none"))

    final = run["state"].get("final")
    if final:
        c = final["campaign"]
        body = f"[b]{c['subject']}[/]  ({c['channel']}, {c['send_window']})\n"
        for v in c["variants"]:
            body += f"\n[magenta]{v['name']}[/]\n{v['body']}\n"
        console.print(Panel(body.strip(), title="Campaign", expand=False))
    color = {"awaiting_approval": "yellow", "activated": "green", "blocked": "red", "failed": "red"}.get(run["status"], "white")
    console.print(f"\nrun [b]{run_id}[/] status: [{color}]{run['status']}[/]")
    if run["error"]:
        console.print(Text(f"error: {run['error']}", style="red"))
    if run["status"] == "awaiting_approval":
        console.print(f"next: [b]python -m agentops approve {run_id} --by <name>[/]")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="agentops")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("goal"); r.add_argument("--budget", type=float)
    sub.add_parser("resume").add_argument("run_id")
    for name in ("approve", "reject"):
        a = sub.add_parser(name); a.add_argument("run_id"); a.add_argument("--by", required=True); a.add_argument("--note")
    sub.add_parser("activate").add_argument("run_id")
    sub.add_parser("show").add_argument("run_id")
    sub.add_parser("runs")
    args = p.parse_args(argv)

    if args.cmd == "run":
        run_id = orchestrator.create_run(args.goal, args.budget)
        console.print(Panel(f"[b]{args.goal}[/]\nrun_id: {run_id}", title="AgentOps run", expand=False))
        orchestrator.execute(run_id, emit)
        summary(run_id)
    elif args.cmd == "resume":
        orchestrator.execute(args.run_id, emit)
        summary(args.run_id)
    elif args.cmd in ("approve", "reject"):
        orchestrator.decide(args.run_id, args.cmd == "approve", args.by, args.note)
        console.print(f"run {args.run_id} {args.cmd}d by {args.by}")
        if args.cmd == "approve":
            console.print(f"next: [b]python -m agentops activate {args.run_id}[/]")
    elif args.cmd == "activate":
        orchestrator.activate(args.run_id, emit)
    elif args.cmd == "show":
        summary(args.run_id)
    elif args.cmd == "runs":
        t = Table(show_edge=False)
        for col in ("run_id", "status", "stage", "cost", "goal"):
            t.add_column(col)
        for r in db.q("""SELECT r.run_id, r.status, r.stage, r.goal, coalesce(sum(c.cost_usd),0) AS cost
                         FROM platform.runs r LEFT JOIN platform.llm_calls c USING (run_id)
                         GROUP BY r.run_id ORDER BY r.created_at DESC LIMIT 20"""):
            t.add_row(str(r["run_id"]), r["status"], r["stage"] or "", f"${r['cost']:.4f}", r["goal"][:60])
        console.print(t)


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except orchestrator.WorkflowError as e:
        console.print(Text(f"refused: {e}", style="red"))
        sys.exit(1)
