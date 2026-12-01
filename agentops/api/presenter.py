"""Build allowlisted API responses from platform tables.

Every value is picked field-by-field into a schema; nothing is passed through wholesale.
Tool outputs get per-tool sanitizers: run_sql previews (warehouse rows, even masked) are
reduced to a row count; only aggregate/metadata outputs are surfaced.

Every string in a response also passes through `redact()`: model-authored text (SQL, plans,
error messages echoed by the database) could contain a literal email address or phone number,
so those patterns are replaced, using the same patterns as the campaign-copy PII check.
"""
import json

from pydantic import BaseModel

from .. import config, db, gateway, orchestrator, tools
from . import runs, schemas

_REDACTIONS = ((tools._EMAIL_RE, "[redacted email]"), (tools._PHONE_RE, "[redacted phone]"))
_NO_REDACT = {"run_id", "id", "content_hash", "content_hash_prefix"}


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def redacted(value, field: str | None = None):
    """Return `value` with every string redacted (recursing into models, lists and dicts)."""
    if field in _NO_REDACT:
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, BaseModel):
        return value.model_copy(update={f: redacted(getattr(value, f), f) for f in type(value).model_fields})
    if isinstance(value, list):
        return [redacted(v) for v in value]
    if isinstance(value, dict):
        return {k: redacted(v, k) for k, v in value.items()}
    return value

SUBMIT_TOOLS = {"submit_plan", "submit_audience", "submit_campaign", "submit_review"}
PROFILE_KEYS = ("size", "top_countries", "plan_tiers", "top_categories",
                "avg_lifetime_value_usd", "avg_days_since_last_order")
POLICY_KEYS = ("audience_size", "members_without_marketing_opt_in", "members_who_unsubscribed",
               "pii_detected_in_copy")


def mode_of(run: dict) -> str:
    return run.get("execution_mode") or "unknown"


def _pick(model, data: dict, **extra):
    fields = {k: data.get(k) for k in model.model_fields if k not in extra}
    return model(**fields, **extra)


def _f(v) -> float:
    return float(v or 0)


def get_run_or_none(run_id) -> dict | None:
    return db.q1("SELECT * FROM platform.runs WHERE run_id = %s", (run_id,))


def billed(run_id) -> float:
    return float(gateway.run_spend(run_id))


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------
def run_summaries(limit: int = 50) -> list[schemas.RunSummary]:
    rows = db.q("""SELECT r.*, coalesce((SELECT sum(cost_usd) FROM platform.llm_calls c WHERE c.run_id = r.run_id), 0) AS billed
                   FROM platform.runs r ORDER BY r.created_at DESC LIMIT %s""", (limit,))
    return [redacted(schemas.RunSummary(
        run_id=str(r["run_id"]), goal=r["goal"], status=r["status"], stage=r["stage"],
        execution_mode=mode_of(r), simulated=mode_of(r) == "simulated",
        created_at=r["created_at"], updated_at=r["updated_at"], billed_usd=_f(r["billed"]))) for r in rows]


def run_detail(run: dict) -> schemas.RunDetail:
    run_id = run["run_id"]
    state = run["state"] or {}
    mode = mode_of(run)

    campaigns, reviews = [], []
    for rev in range(orchestrator.MAX_REVISIONS + 1):
        suffix = "" if rev == 0 else f".r{rev}"
        if "campaign" + suffix in state:
            c = state["campaign" + suffix]
            campaigns.append(schemas.Campaign(
                revision=rev, channel=c["channel"], subject=c["subject"], send_window=c["send_window"],
                rationale=c["rationale"], variants=[schemas.Variant(name=v["name"], body=v["body"]) for v in c["variants"]]))
        if "review" + suffix in state:
            reviews.append(_pick(schemas.Review, state["review" + suffix], revision=rev))

    policy = None
    final = state.get("final")
    if final and final.get("policy_checks"):
        checks = final["policy_checks"]
        policy = schemas.PolicyChecks(
            **{k: checks[k] for k in POLICY_KEYS},
            violations=tools.hard_violations(checks, final["campaign"]["channel"]))

    approval = None
    a = db.q1("""SELECT decision, decided_by, note, created_at, content_hash FROM platform.approvals
                 WHERE run_id = %s ORDER BY id DESC LIMIT 1""", (run_id,))
    if a:
        current = orchestrator.content_hash(state) if final and "audience" in state else None
        approval = schemas.Approval(
            decision=a["decision"], decided_by=a["decided_by"], note=a["note"], decided_at=a["created_at"],
            content_hash_prefix=(a["content_hash"] or "")[:12],
            matches_current_content=bool(current and a["content_hash"] == current))

    current_hash = orchestrator.content_hash(state) if final and "audience" in state else None
    rows = db.q("""SELECT decision, decided_by, note, created_at, content_hash FROM platform.approvals
                   WHERE run_id = %s ORDER BY id""", (run_id,))
    decisions = []
    for i, r in enumerate(rows):
        matches = bool(current_hash and r["content_hash"] == current_hash)
        state_ = ("invalidated" if r["decision"] == "approved" and not matches
                  else "current" if i == len(rows) - 1 else "superseded")
        decisions.append(schemas.Decision(
            decision=r["decision"], decided_by=r["decided_by"], note=r["note"], decided_at=r["created_at"],
            content_hash_prefix=(r["content_hash"] or "")[:12], matches_current_content=matches, state=state_))

    syncs = [schemas.Sync(destination=s["destination"], audience_name=s["audience_name"], added=s["added"],
                          removed=s["removed"], unchanged=s["unchanged"], status=s["status"],
                          synced_at=s["created_at"], activated_by=s["activated_by"])
             for s in db.q("""SELECT destination, audience_name, added, removed, unchanged, status, created_at,
                                     activated_by
                              FROM platform.syncs WHERE run_id = %s ORDER BY id""", (run_id,))]
    sync = syncs[-1] if syncs else None
    attempts = [schemas.ActivationAttempt(attempted_by=a["attempted_by"], outcome=a["outcome"], reason=a["reason"],
                                          attempted_at=a["created_at"])
                for a in db.q("""SELECT attempted_by, outcome, reason, created_at FROM platform.activation_attempts
                                 WHERE run_id = %s ORDER BY id""", (run_id,))]

    executing = db.q1("""SELECT lease_owner IS NOT NULL AND lease_expires_at > now() AS e
                         FROM platform.runs WHERE run_id = %s""", (run_id,))["e"]
    return redacted(schemas.RunDetail(
        run_id=str(run_id), goal=run["goal"], status=run["status"], stage=run["stage"], error=run["error"],
        execution_mode=mode, simulated=mode == "simulated",
        scenario=runs.scenario_of(run_id) if mode == "simulated" else None,
        created_by=run.get("created_by"), created_at=run["created_at"], updated_at=run["updated_at"],
        executing=bool(executing), budget_usd=_f(run["budget_usd"]),
        committed_usd=float(gateway.committed_spend(run_id)), billed_usd=billed(run_id),
        plan=_pick(schemas.Plan, state["plan"]) if "plan" in state else None,
        audience=_pick(schemas.Audience, state["audience"]) if "audience" in state else None,
        campaigns=campaigns, reviews=reviews, policy=policy, approval=approval, sync=sync,
        content_hash=current_hash, decisions=decisions, syncs=syncs, activation_attempts=attempts))


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------
def _tool_detail(tool: str, output: str) -> dict | None:
    try:
        data = json.loads(output)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if tool == "run_sql":
        return {"total_rows": data.get("total_rows")}            # preview rows are never exposed
    if tool == "describe_schema":
        return {"tables": {t: v.get("row_count") for t, v in (data.get("tables") or {}).items()}}
    if tool == "get_audience_profile":
        return {k: data.get(k) for k in PROFILE_KEYS if k in data}
    if tool == "run_policy_checks":
        return {k: data.get(k) for k in POLICY_KEYS if k in data}
    return None


def _tool_item(r: dict) -> schemas.TimelineItem:
    tool, args = r["tool"], r["input"] or {}
    if r["denied_by"]:
        status, summary = "denied", f"blocked by policy `{r['denied_by']}`"
    elif r["is_error"]:
        status, summary = "error", (r["output"] or "error")[:300]
    else:
        status = "ok"
        if tool == "run_sql":
            rows = _tool_detail(tool, r["output"]) or {}
            summary = f"query returned {rows.get('total_rows')} rows"
        elif tool in SUBMIT_TOOLS:
            summary = "submitted and accepted by platform validation"
        else:
            summary = tool.replace("_", " ")
    sql = args.get("sql") if tool in ("run_sql", "submit_audience") and isinstance(args.get("sql"), str) else None
    return schemas.TimelineItem(
        id=f"tool:{r['id']}", at=r["created_at"], type="tool_call", agent=r["agent"], summary=summary,
        status=status, tool=tool, sql=sql, denied_by=r["denied_by"], latency_ms=r["latency_ms"],
        detail=_tool_detail(tool, r["output"]) if status == "ok" else None)


def in_flight(run_id) -> list[schemas.InFlightCall]:
    """Model calls awaiting a response.

    The gateway reserves budget immediately before sending each request and closes the
    reservation when the attempt ends: settled (success/refusal), released (HTTP error) or
    unknown (timeout, connection error, unexpected exception). Only a crashed worker leaves a
    reservation open, so a reservation counts only while the run's lease is live AND it was made
    after the lease's latest renewal (a worker always renews right before reserving, and runs
    one call at a time), which excludes reservations abandoned by an earlier worker.
    """
    rows = db.q(
        """SELECT b.agent, b.created_at
           FROM platform.budget_reservations b JOIN platform.runs r USING (run_id)
           WHERE b.run_id = %s AND b.status = 'reserved'
             AND r.lease_owner IS NOT NULL AND r.lease_expires_at > now()
             AND b.created_at >= r.lease_expires_at - make_interval(secs => %s)
           ORDER BY b.created_at""",
        (run_id, config.LEASE_SECONDS))
    return [schemas.InFlightCall(agent=r["agent"], since=r["created_at"]) for r in rows]


def timeline(run: dict) -> schemas.Timeline:
    run_id = run["run_id"]
    simulated = mode_of(run) == "simulated"
    items: list[schemas.TimelineItem] = []
    for e in db.q("SELECT id, agent, kind, message, created_at FROM platform.run_events WHERE run_id = %s", (run_id,)):
        status = {"denied": "denied", "error": "error"}.get(e["kind"], "info")
        message = e["message"]
        if e["kind"] == "created":  # api bookkeeping: expose mode/scenario only
            meta = json.loads(message)
            message = f"run created ({meta.get('mode')}" + (f", scenario {meta['scenario']}" if meta.get("scenario") else "") + ")"
        items.append(schemas.TimelineItem(id=f"event:{e['id']}", at=e["created_at"], type="event",
                                          agent=e["agent"], summary=message[:1000], status=status, kind=e["kind"]))
    for c in db.q("SELECT * FROM platform.llm_calls WHERE run_id = %s", (run_id,)):
        items.append(schemas.TimelineItem(
            id=f"llm:{c['id']}", at=c["created_at"], type="llm_call", agent=c["agent"],
            summary=(f"scripted model reply ({c['stop_reason']})" if simulated else f"model call ({c['stop_reason']})"),
            status="error" if c["stop_reason"] == "refusal" else "ok",
            model=None if simulated else c["model"], input_tokens=c["input_tokens"], output_tokens=c["output_tokens"],
            cost_usd=_f(c["cost_usd"]), latency_ms=c["latency_ms"], attempts=c["attempts"]))
    for t in db.q("SELECT * FROM platform.tool_calls WHERE run_id = %s", (run_id,)):
        items.append(_tool_item(t))
    for a in db.q("""SELECT * FROM platform.llm_attempts WHERE run_id = %s AND outcome = 'error'""", (run_id,)):
        items.append(schemas.TimelineItem(
            id=f"attempt:{a['id']}", at=a["created_at"], type="retry", agent=a["agent"],
            summary=f"attempt {a['attempt']} failed ({a['failure_category']})"
                    + ("; retrying" if a["will_retry"] else "; giving up"),
            status="error", failure_category=a["failure_category"], http_status=a["http_status"],
            retry_delay_ms=a["retry_delay_ms"], latency_ms=a["latency_ms"]))
    order = {"event": 0, "retry": 1, "llm_call": 2, "tool_call": 3}
    items.sort(key=lambda i: (i.at, order[i.type], int(i.id.split(":")[1])))
    return redacted(schemas.Timeline(run_id=str(run_id), execution_mode=mode_of(run), items=items,
                                     in_flight=in_flight(run_id)))


# ---------------------------------------------------------------------------
# Costs
# ---------------------------------------------------------------------------
def costs(run: dict) -> schemas.Costs:
    run_id = run["run_id"]
    mode = mode_of(run)
    by_agent = [schemas.AgentCost(agent=r["agent"], llm_calls=r["n"], input_tokens=int(r["i"]), output_tokens=int(r["o"]),
                                  cost_usd=_f(r["c"]), latency_ms=int(r["l"]))
                for r in db.q("""SELECT agent, count(*) AS n, sum(input_tokens) AS i, sum(output_tokens) AS o,
                                        sum(cost_usd) AS c, sum(latency_ms) AS l
                                 FROM platform.llm_calls WHERE run_id = %s GROUP BY agent ORDER BY min(id)""", (run_id,))]
    ledger = db.q1("""SELECT coalesce(sum(reserved_usd) FILTER (WHERE status = 'unknown'), 0) AS unknown,
                             coalesce(sum(reserved_usd) FILTER (WHERE status = 'reserved'), 0) AS open,
                             count(*) FILTER (WHERE overrun) AS overruns
                      FROM platform.budget_reservations WHERE run_id = %s""", (run_id,))
    attempts = {r["failure_category"]: r["n"] for r in db.q(
        """SELECT failure_category, count(*) AS n FROM platform.llm_attempts
           WHERE run_id = %s AND outcome <> 'success' GROUP BY 1""", (run_id,))}
    return schemas.Costs(
        run_id=str(run_id), cost_basis={"live": "billed", "simulated": "synthetic"}.get(mode, "unknown"),
        budget_usd=_f(run["budget_usd"]), committed_usd=float(gateway.committed_spend(run_id)),
        billed_usd=billed(run_id), possibly_billed_usd=_f(ledger["unknown"]),
        open_reservations_usd=_f(ledger["open"]), overruns=ledger["overruns"],
        failed_attempts_by_category=attempts, by_agent=by_agent)
