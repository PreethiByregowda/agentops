"""Run creation with execution mode + daily live spend cap.

Daily cap model: a live run *allocates* its full per-run budget against the cap when it is
created. The per-run budget is already enforced by the gateway's reservation ledger, so the
sum of allocations bounds actual spend: sum(allocated today) <= cap => spend today <= cap.
The check and the insert happen in one transaction under an advisory lock, so concurrent
requests serialize and cannot jointly exceed the cap.
"""
import json
from decimal import Decimal

from .. import db, orchestrator
from . import events

CAP_LOCK = "agentops:daily_live_cap"
TODAY_UTC = "(date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')"


class DailyCapExceeded(Exception):
    pass


def live_allocated_today() -> Decimal:
    row = db.q1(f"""SELECT coalesce(sum(budget_usd), 0) AS s FROM platform.runs
                    WHERE execution_mode = 'live' AND created_at >= {TODAY_UTC}""")
    return Decimal(row["s"])


def create(goal: str, mode: str, principal: str, budget: Decimal, *, cap: Decimal | None = None,
           scenario: str | None = None) -> str:
    with db.platform().transaction():
        if mode == "live":
            db.q("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (CAP_LOCK,))
            allocated = live_allocated_today()
            if allocated + budget > cap:
                raise DailyCapExceeded(
                    f"daily live budget cap ${cap} reached (${allocated} allocated today, run needs ${budget})")
        run_id = orchestrator.create_run(goal, budget)  # same connection: part of this transaction
        db.q("UPDATE platform.runs SET execution_mode = %s, created_by = %s WHERE run_id = %s",
             (mode, principal, run_id))
    events.record(run_id, "api", "api", "created",
                  json.dumps({"mode": mode, "scenario": scenario, "by": principal}))
    return run_id


def scenario_of(run_id) -> str | None:
    row = db.q1("""SELECT message FROM platform.run_events
                   WHERE run_id = %s AND source = 'api' AND kind = 'created' ORDER BY id LIMIT 1""", (run_id,))
    return json.loads(row["message"]).get("scenario") if row else None
