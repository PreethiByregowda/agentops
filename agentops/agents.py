"""Agent runtime + the four agents of the campaign workflow.

The runtime is the "golden path": an agent is just (system prompt, tools, terminal
tool, effort). Checkpointing, tracing, budgets and guardrails come for free.
"""
from dataclasses import dataclass
from typing import Callable

from . import config, db, tools
from .gateway import Gateway
from .tools import Tool, obj

EventFn = Callable[[str, str, str], None]  # (agent, kind, message)


class AgentError(Exception):
    pass


@dataclass
class Agent:
    name: str
    system: str
    tools: list[Tool]
    effort: str = "low"

    @property
    def terminal(self) -> Tool:
        return next(t for t in self.tools if t.permission == "terminal")

    # -- checkpoints: append-only transcript, one row per completed turn ----------
    def _load(self, run_id) -> tuple[list, int]:
        row = db.q1(
            """SELECT turn, messages FROM platform.agent_checkpoints
               WHERE run_id = %s AND agent = %s ORDER BY turn DESC LIMIT 1""",
            (run_id, self.name),
        )
        return (row["messages"], row["turn"] + 1) if row else ([], 0)

    def _save(self, run_id, turn: int, messages: list) -> None:
        db.q(
            """INSERT INTO platform.agent_checkpoints (run_id, agent, turn, messages)
               VALUES (%s,%s,%s,%s) ON CONFLICT (run_id, agent, turn) DO NOTHING""",
            (run_id, self.name, turn, db.jsonb(messages)),
        )

    def run(self, gw: Gateway, run_id, task: str, emit: EventFn,
            heartbeat: Callable[[], None] | None = None) -> dict:
        """`heartbeat` is called before every model call; it raises if this worker has lost
        its lease on the run, so a superseded worker stops before spending more."""
        messages, start = self._load(run_id)
        if messages:
            emit(self.name, "resume", f"resuming from checkpoint at turn {start}")
        else:
            messages = [{"role": "user", "content": task}]
        by_name = {t.name: t for t in self.tools}

        for turn in range(start, config.MAX_AGENT_TURNS):
            if heartbeat is not None:
                heartbeat()
            resp = gw.call(run_id=run_id, agent=self.name, system=self.system,
                           messages=messages, tools=[t.spec() for t in self.tools], effort=self.effort)
            # Append the full content unchanged (incl. thinking blocks) - append-only history.
            messages.append({"role": "assistant", "content": [b.to_dict() for b in resp.content]})
            if resp.stop_reason == "max_tokens":
                raise AgentError(f"{self.name}: hit max_tokens")

            for b in resp.content:
                if b.type == "text" and b.text.strip():
                    emit(self.name, "think", b.text.strip())

            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            if not tool_uses:
                messages.append({"role": "user", "content":
                                 f"Submit your result by calling the `{self.terminal.name}` tool."})
                self._save(run_id, turn, messages)
                continue

            results, final = [], None
            for tu in tool_uses:
                tool = by_name.get(tu.name)
                if tool is None:
                    outcome = tools.deny_unknown_tool(tu.name, tu.input, run_id=run_id, agent=self.name)
                else:
                    outcome = tools.execute(tool, tu.input, run_id=run_id, agent=self.name)
                kind = "denied" if outcome.denied_by else ("error" if outcome.is_error else "tool")
                emit(self.name, kind, _describe(tu.name, tu.input, outcome))
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": outcome.content, "is_error": outcome.is_error})
                if outcome.terminal_output is not None:
                    final = outcome.terminal_output
            messages.append({"role": "user", "content": results})
            self._save(run_id, turn, messages)
            if final is not None:
                return final

        raise AgentError(f"{self.name}: exceeded {config.MAX_AGENT_TURNS} turns")


def _describe(name: str, args: dict, outcome) -> str:
    if name == "run_sql":
        detail = " ".join(args.get("sql", "").split())[:140]
        return f"run_sql: {detail}" + ("" if outcome.is_error else "  ✓")
    if outcome.is_error:
        return f"{name}: {outcome.content[:200]}"
    return name


# ---------------------------------------------------------------------------
# Agent definitions
# ---------------------------------------------------------------------------
CHANNELS = ["email", "sms", "paid_social"]


def planner() -> Agent:
    return Agent(
        name="planner",
        effort="low",
        system=(
            "You are the planning agent in a marketing automation platform. Turn a "
            "marketer's business goal into a precise, executable campaign plan that "
            "downstream agents (data, campaign, compliance) will follow. Be concrete "
            "about who is in the audience and how success is measured. Respect consent: "
            "plans must only target customers who opted in to marketing. Submit with "
            "`submit_plan`."
        ),
        tools=[Tool(
            name="submit_plan",
            description="Submit the final campaign plan.",
            permission="terminal",
            input_schema=obj({
                "objective": {"type": "string"},
                "audience_brief": {"type": "string", "description": "Precise definition of who to target, in plain language with thresholds."},
                "success_metric": {"type": "string"},
                "channels": {"type": "array", "items": {"type": "string", "enum": CHANNELS}},
                "constraints": {"type": "array", "items": {"type": "string"}},
            }),
            fn=lambda **plan: tools.validate_plan(plan),
        )],
    )


def data_agent() -> Agent:
    def submit_audience(name: str, sql: str, rationale: str) -> dict:
        size = tools.validate_audience_sql(sql)
        return {"name": name, "sql": sql, "rationale": rationale, "size": size}

    return Agent(
        name="data",
        effort="medium",
        system=(
            "You are the data agent. You translate an audience brief into a correct "
            "Postgres query over the `warehouse` schema. Work like a careful analytics "
            "engineer: inspect the schema first, test intermediate queries, sanity-check "
            "counts, and make sure the audience honours consent (marketing_opt_in) and "
            "excludes customers who unsubscribed. The final query must return one row per "
            "customer with a `customer_id` column. Contact fields are redacted in query "
            "results by design; you don't need them. Submit with `submit_audience`; if the "
            "platform rejects it, fix the issue and resubmit."
        ),
        tools=[
            Tool(name="describe_schema", description="List warehouse tables, columns, types, row counts and today's date.",
                 input_schema=obj({}), fn=tools.describe_schema),
            Tool(name="run_sql", description="Run a read-only SELECT against the warehouse. Returns total row count and a 20-row preview.",
                 input_schema=obj({"sql": {"type": "string"}}), fn=tools.run_sql),
            Tool(name="submit_audience", permission="terminal",
                 description="Submit the final audience. `name` is snake_case, e.g. lapsed_openers_winback.",
                 input_schema=obj({"name": {"type": "string"}, "sql": {"type": "string"}, "rationale": {"type": "string"}}),
                 fn=submit_audience),
        ],
    )


def campaign_agent(audience_sql: str, allowed_channels: list[str]) -> Agent:
    return Agent(
        name="campaign",
        effort="low",
        system=(
            "You are the lifecycle marketing agent. Given a plan and an audience, write a "
            "campaign: pick the best channel from the plan, write a subject line and 2-3 "
            "message variants for A/B testing, and choose a send window. Ground the copy "
            "in the audience profile (use `get_audience_profile`). Personalize with "
            "{{first_name}} merge tags only; never include real contact details. If you "
            "receive reviewer feedback, address every issue. Submit with `submit_campaign`."
        ),
        tools=[
            Tool(name="get_audience_profile", description="Aggregate profile of the audience: size, countries, tiers, LTV, recency, top categories.",
                 input_schema=obj({}), fn=lambda: tools.audience_profile(audience_sql)),
            Tool(name="submit_campaign", permission="terminal", description="Submit the campaign.",
                 input_schema=obj({
                     "channel": {"type": "string", "enum": CHANNELS},
                     "subject": {"type": "string"},
                     "variants": {"type": "array", "items": obj({"name": {"type": "string"}, "body": {"type": "string"}})},
                     "send_window": {"type": "string"},
                     "rationale": {"type": "string"},
                 }),
                 fn=lambda **c: tools.validate_campaign(c, allowed_channels)),
        ],
    )


def reviewer_agent(audience_sql: str, campaign: dict) -> Agent:
    return Agent(
        name="reviewer",
        effort="low",
        system=(
            "You are the compliance and quality reviewer. Nothing ships without your "
            "sign-off. Always run `run_policy_checks` first; any hard-rule violation means "
            "`block` (audience problem) or `revise` (copy problem). Also judge whether the "
            "campaign actually serves the plan's objective and whether the copy is on-brand "
            "and non-manipulative. Approve only if everything passes. Submit with `submit_review`."
        ),
        tools=[
            Tool(name="run_policy_checks", description="Deterministic consent, unsubscribe and PII checks on the audience and copy.",
                 input_schema=obj({}), fn=lambda: tools.policy_checks(audience_sql, campaign)),
            Tool(name="submit_review", permission="terminal", description="Submit the review decision.",
                 input_schema=obj({
                     "decision": {"type": "string", "enum": ["approve", "revise", "block"]},
                     "issues": {"type": "array", "items": {"type": "string"}},
                     "summary": {"type": "string"},
                 }),
                 fn=lambda **r: r),
        ],
    )
