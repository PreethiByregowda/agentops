"""Workflow orchestration: plan -> audience -> campaign -> review -> policy gate -> [human] -> activate.

Each stage's output is persisted on the run, so a crashed run resumes at the first
incomplete stage (and within a stage, at the agent's last checkpointed turn).

Concurrency model:
  - execute(): a worker must hold the run's lease. The lease is claimed atomically,
    renewed before every model call, and fenced: every state write requires the lease,
    so a worker that lost it (expired + taken over) stops instead of racing the new owner.
  - decide() / activate(): the run row is locked for the decision, and approval integrity
    is re-checked inside the lock.
  - activate(): an advisory lock per (audience, destination) serializes syncs of the same
    audience from different runs, so membership diffs are computed one at a time.
"""
import hashlib
import json
import logging
import os
import socket
import threading
import uuid

import anthropic

from . import config, db, tools
from .agents import AgentError, campaign_agent, data_agent, planner, reviewer_agent
from .gateway import BudgetExceeded, Gateway, ModelRefused

MAX_REVISIONS = 1
MAX_GOAL_CHARS = 2000
DESTINATION = "mock_crm"  # internal destination table; nothing leaves the platform
EXECUTABLE = ("queued", "running", "failed")
log = logging.getLogger("agentops.orchestrator")


class WorkflowError(Exception):
    """A request the workflow refuses (bad input, wrong state, stale approval, busy run)."""


class LeaseLost(Exception):
    """This worker no longer owns the run; another worker took it over."""


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"


def create_run(goal: str, budget_usd=None) -> str:
    goal = (goal or "").strip()
    if not goal:
        raise WorkflowError("Goal must not be empty.")
    if len(goal) > MAX_GOAL_CHARS:
        raise WorkflowError(f"Goal exceeds {MAX_GOAL_CHARS} characters.")
    row = db.q1(
        "INSERT INTO platform.runs (goal, budget_usd) VALUES (%s, %s) RETURNING run_id",
        (goal, budget_usd if budget_usd is not None else config.RUN_BUDGET_USD),
    )
    return str(row["run_id"])


def get_run(run_id) -> dict:
    run = db.q1("SELECT * FROM platform.runs WHERE run_id = %s", (run_id,))
    if not run:
        raise WorkflowError(f"No run {run_id}")
    return run


def _update(run_id, owner: str | None = None, **fields) -> None:
    """Update the run. With `owner`, the write is fenced: it only applies while that
    worker still holds the lease (and renews it); otherwise LeaseLost is raised."""
    sets = ", ".join(f"{k} = %s" for k in fields)
    vals = [db.jsonb(v) if k == "state" else v for k, v in fields.items()]
    if owner is None:
        db.q(f"UPDATE platform.runs SET {sets}, updated_at = now() WHERE run_id = %s", (*vals, run_id))
        return
    row = db.q1(
        f"""UPDATE platform.runs
            SET {sets + ', ' if sets else ''}updated_at = now(),
                lease_expires_at = now() + make_interval(secs => %s)
            WHERE run_id = %s AND lease_owner = %s RETURNING run_id""",
        (*vals, config.LEASE_SECONDS, run_id, owner))
    if row is None:
        raise LeaseLost(f"worker {owner} lost the lease on run {run_id}")


# ---------------------------------------------------------------------------
# Execution lease
# ---------------------------------------------------------------------------
def claim(run_id, owner: str) -> dict | None:
    """Atomically take the lease if the run is executable and unleased (or the lease expired)."""
    return db.q1(
        """UPDATE platform.runs
           SET lease_owner = %s, lease_expires_at = now() + make_interval(secs => %s),
               status = 'running', error = NULL, updated_at = now()
           WHERE run_id = %s AND status = ANY(%s)
             AND (lease_owner IS NULL OR lease_expires_at < now())
           RETURNING *""",
        (owner, config.LEASE_SECONDS, run_id, list(EXECUTABLE)))


def release_lease(run_id, owner: str) -> None:
    db.q("""UPDATE platform.runs SET lease_owner = NULL, lease_expires_at = NULL
            WHERE run_id = %s AND lease_owner = %s""", (run_id, owner))


def execute(run_id: str, emit, gateway: Gateway | None = None, owner: str | None = None) -> dict:
    owner = owner or worker_id()
    run = claim(run_id, owner)
    if run is None:
        current = get_run(run_id)
        if current["status"] not in EXECUTABLE:
            emit("platform", "info", f"run is {current['status']}; nothing to execute")
            return current
        raise WorkflowError(f"run {run_id} is being executed by another worker "
                            f"(lease held until {current['lease_expires_at']})")

    state = run["state"] or {}
    gw = gateway or Gateway()
    heartbeat = lambda: _update(run_id, owner=owner)  # noqa: E731 - renew + fence before each model call

    def stage(key: str, fn):
        if key in state:
            emit("platform", "skip", f"stage `{key}` already complete (resumed)")
            return state[key]
        state[key] = fn()
        _update(run_id, owner=owner, state=state, stage=key)
        return state[key]

    try:
        plan = stage("plan", lambda: planner().run(gw, run_id, f"Business goal: {run['goal']}", emit, heartbeat))
        audience = stage("audience", lambda: data_agent().run(
            gw, run_id, "Build the audience for this plan.\n\n" + json.dumps(plan, indent=2), emit, heartbeat))
        emit("platform", "info", f"audience `{audience['name']}` validated: {audience['size']} customers")

        feedback = None
        for attempt in range(MAX_REVISIONS + 1):
            suffix = "" if attempt == 0 else f".r{attempt}"

            def write_campaign():
                agent = campaign_agent(audience["sql"], plan["channels"])
                agent.name += suffix
                task = (f"Plan:\n{json.dumps(plan, indent=2)}\n\nAudience: {audience['name']} "
                        f"({audience['size']} customers). {audience['rationale']}")
                if feedback:
                    task += "\n\nReviewer feedback to address:\n- " + "\n- ".join(feedback)
                return agent.run(gw, run_id, task, emit, heartbeat)

            campaign = stage("campaign" + suffix, write_campaign)

            def review():
                agent = reviewer_agent(audience["sql"], campaign)
                agent.name += suffix
                task = (f"Plan:\n{json.dumps(plan, indent=2)}\n\nAudience SQL:\n{audience['sql']}\n\n"
                        f"Campaign:\n{json.dumps(campaign, indent=2)}")
                return agent.run(gw, run_id, task, emit, heartbeat)

            verdict = stage("review" + suffix, review)
            emit("reviewer", "verdict", f"{verdict['decision'].upper()}: {verdict['summary']}")
            if verdict["decision"] != "revise":
                break
            feedback = verdict["issues"]

        # Deterministic policy gate: the reviewer agent advises, the platform decides.
        checks = tools.policy_checks(audience["sql"], campaign)
        violations = tools.hard_violations(checks, campaign["channel"])
        state["final"] = {"campaign": campaign, "review": verdict, "policy_checks": checks}

        if violations:
            if verdict["decision"] == "approve":
                emit("platform", "denied", "policy gate overrode reviewer approval: " + "; ".join(violations))
            _update(run_id, owner=owner, state=state, status="blocked", error="policy gate: " + "; ".join(violations))
        elif verdict["decision"] == "approve":
            _update(run_id, owner=owner, state=state, status="awaiting_approval")
        else:
            _update(run_id, owner=owner, state=state, status="blocked",
                    error="; ".join(verdict["issues"]) or verdict["summary"])
    except LeaseLost as e:
        # Another worker owns the run now: stop without touching its status.
        emit("platform", "error", str(e))
        return get_run(run_id)
    except (AgentError, BudgetExceeded, ModelRefused, anthropic.APIError) as e:
        try:
            _update(run_id, owner=owner, status="failed", error=f"{type(e).__name__}: {e}")
        except LeaseLost:
            pass
        emit("platform", "error", f"{type(e).__name__}: {e}")
    finally:
        release_lease(run_id, owner)
    return get_run(run_id)


# ---------------------------------------------------------------------------
# Human-in-the-loop + activation
# ---------------------------------------------------------------------------
def content_hash(state: dict) -> str:
    """What a human approves: the exact audience query and campaign."""
    payload = {"audience_sql": state["audience"]["sql"], "campaign": state["final"]["campaign"]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _lock_run(run_id) -> dict:
    run = db.q1("SELECT * FROM platform.runs WHERE run_id = %s FOR UPDATE", (run_id,))
    if not run:
        raise WorkflowError(f"No run {run_id}")
    return run


def decide(run_id: str, approved: bool, by: str, note: str | None = None,
           expected_hash: str | None = None) -> None:
    """Record a human decision. With `expected_hash`, the decision applies only if the run's content
    still hashes to it, checked inside the row lock, so a person can only approve what they reviewed.
    (The CLI omits it and behaves as before.)"""
    with db.platform().transaction():
        run = _lock_run(run_id)  # concurrent decisions serialize here; only the first sees awaiting_approval
        if run["status"] != "awaiting_approval":
            raise WorkflowError(f"Run is {run['status']}, not awaiting_approval")
        current = content_hash(run["state"])
        if expected_hash is not None and expected_hash != current:
            raise WorkflowError("The audience or campaign changed since it was reviewed; reload and review it again")
        db.q("""INSERT INTO platform.approvals (run_id, decision, decided_by, note, content_hash)
                VALUES (%s,%s,%s,%s,%s)""",
             (run_id, "approved" if approved else "rejected", by, note, current))
        _update(run_id, status="approved" if approved else "rejected")


def _audit_unsuccessful_activation(run_id, by: str | None, outcome: str, reason: str) -> None:
    """Durably record a refused/failed activation attempt. Runs after the activation transaction has
    rolled back (or committed an invalidation). Never masks the original error."""
    try:
        if db.q1("SELECT 1 AS ok FROM platform.runs WHERE run_id = %s", (run_id,)):
            db.q("""INSERT INTO platform.activation_attempts (run_id, attempted_by, outcome, reason)
                    VALUES (%s, %s, %s, %s)""", (run_id, by, outcome, reason[:500]))
    except Exception:
        log.exception("could not record %s activation attempt for %s", outcome, run_id)


def activate(run_id: str, emit, by: str | None = None) -> dict:
    """Reverse-ETL sync to the mock destination, recorded with the activating principal.

    Every attempt is audited in platform.activation_attempts: a success inside the sync transaction
    (atomically with the sync row), a refusal or failure after the transaction is gone. A failure
    rolls the whole sync back (membership and sync row), so retrying is safe.
    (The CLI omits `by` and behaves as before.)
    """
    try:
        added, removed, unchanged = _activate(run_id, by)
    except WorkflowError as e:
        _audit_unsuccessful_activation(run_id, by, "refused", str(e))
        raise
    except Exception as e:
        _audit_unsuccessful_activation(run_id, by, "failed", type(e).__name__)  # class only: no raw error text
        raise
    emit("activation", "info", f"{DESTINATION}: +{added} added, -{removed} removed, {unchanged} unchanged")
    return get_run(run_id)


def _activate(run_id: str, by: str | None) -> tuple[int, int, int]:
    invalidated = False
    with db.platform().transaction():
        run = _lock_run(run_id)  # concurrent activations of this run serialize; later ones see 'activated'
        if run["status"] != "approved":
            raise WorkflowError(f"Run is {run['status']}; it must be approved before activation")
        approval = db.q1("SELECT decision, content_hash FROM platform.approvals WHERE run_id = %s "
                         "ORDER BY id DESC LIMIT 1", (run_id,))
        if not approval or approval["decision"] != "approved":
            raise WorkflowError("No valid human approval on record")
        if approval["content_hash"] != content_hash(run["state"]):
            # Commit the invalidation (status back to awaiting_approval), then refuse.
            _update(run_id, status="awaiting_approval", error="approval invalidated: content changed after approval")
            invalidated = True
        else:
            audience = run["state"]["audience"]
            name = audience["name"]
            # Serialize syncs of the same audience across runs (membership is shared state).
            db.q("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{name}|{DESTINATION}",))
            current = {r["customer_id"] for r in tools.agent_query(
                f"SELECT DISTINCT customer_id FROM ({tools.check_sql(audience['sql'])}) q")}
            existing = {r["customer_id"] for r in db.q(
                "SELECT customer_id FROM platform.audience_members WHERE audience_name=%s AND destination=%s",
                (name, DESTINATION))}
            added, removed = current - existing, existing - current
            if removed:
                db.q("DELETE FROM platform.audience_members WHERE audience_name=%s AND destination=%s "
                     "AND customer_id = ANY(%s)", (name, DESTINATION, list(removed)))
            if added:
                with db.platform().cursor() as cur:
                    cur.executemany(
                        "INSERT INTO platform.audience_members (audience_name, destination, customer_id) "
                        "VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                        [(name, DESTINATION, cid) for cid in added])
            sync = db.q1("""INSERT INTO platform.syncs
                            (run_id, audience_name, destination, added, removed, unchanged, status, activated_by)
                            VALUES (%s,%s,%s,%s,%s,%s,'success',%s) RETURNING id""",
                         (run_id, name, DESTINATION, len(added), len(removed), len(current & existing), by))
            db.q("""INSERT INTO platform.activation_attempts (run_id, attempted_by, outcome, sync_id)
                    VALUES (%s, %s, 'succeeded', %s)""", (run_id, by, sync["id"]))
            _update(run_id, status="activated")
    if invalidated:
        raise WorkflowError("Audience or campaign changed after approval; re-approval required")
    return len(added), len(removed), len(current & existing)
