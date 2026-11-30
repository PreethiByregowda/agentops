"""F2 timeline API: event kinds, simulated model honesty, in-flight calls, redaction."""
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from agentops import config, db, orchestrator
from agentops.api.app import create_app
from evals import dataset as d
from evals import scenarios as s
from evals.scripted import ScriptedModel
from tests.test_api import AUTH, client, live_settings, settings, simulated


def timeline(c, run_id):
    return c.get(f"/api/runs/{run_id}/timeline").json()


def reserve_row(run_id, agent="data", status="reserved", age_s=0):
    db.q("""INSERT INTO platform.budget_reservations
            (run_id, call_id, attempt, agent, max_tokens, reserved_usd, status, created_at)
            VALUES (%s, %s, 1, %s, 1000, 0.01, %s, now() - make_interval(secs => %s))""",
         (run_id, str(uuid.uuid4()), agent, status, age_s))


def set_lease(run_id, renewed_s_ago=None, expired=False):
    """renewed_s_ago=None removes the lease; expired=True makes it lapsed."""
    if renewed_s_ago is None and not expired:
        db.q("UPDATE platform.runs SET lease_owner = NULL, lease_expires_at = NULL WHERE run_id = %s", (run_id,))
    elif expired:
        db.q("""UPDATE platform.runs SET lease_owner = 'worker-x', lease_expires_at = now() - interval '1 second'
                WHERE run_id = %s""", (run_id,))
    else:
        db.q("""UPDATE platform.runs SET lease_owner = 'worker-x',
                lease_expires_at = now() + make_interval(secs => %s) WHERE run_id = %s""",
             (config.LEASE_SECONDS - renewed_s_ago, run_id))


@pytest.mark.eval_case("API-018")
def test_events_expose_kind(ev):
    c = client()
    items = timeline(c, simulated(c, "revise"))["items"]
    kinds = {i["kind"] for i in items if i["type"] == "event"}
    ev.observe(kinds=sorted(kinds))
    assert {"created", "execution", "tool", "verdict", "info"} <= kinds
    assert all(i["kind"] is None for i in items if i["type"] != "event")
    verdicts = [i["summary"] for i in items if i["kind"] == "verdict"]
    assert verdicts[0].startswith("REVISE") and verdicts[-1].startswith("APPROVE")


@pytest.mark.eval_case("API-019")
def test_simulated_calls_name_no_model(ev):
    c = client()
    sim = [i for i in timeline(c, simulated(c))["items"] if i["type"] == "llm_call"]
    assert sim and all(i["model"] is None for i in sim)
    assert all(i["summary"].startswith("scripted model reply") for i in sim)
    # The stored row still records what the scripted gateway reported; only the API stops repeating it.
    assert db.q1("SELECT model FROM platform.llm_calls LIMIT 1")["model"] == "claude-opus-5-5"

    live = client(**live_settings())
    run_id = live.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH).json()["run_id"]
    live_calls = [i for i in timeline(live, run_id)["items"] if i["type"] == "llm_call"]
    ev.observe(simulated_models=sorted({str(i["model"]) for i in sim}),
               live_models=sorted({str(i["model"]) for i in live_calls}))
    assert live_calls and all(i["model"] == "claude-opus-5-5" for i in live_calls)


@pytest.mark.eval_case("API-020")
def test_in_flight_only_while_genuinely_in_flight(ev):
    c = client()
    run_id = orchestrator.create_run("in-flight fixture")
    observed = {}

    set_lease(run_id, renewed_s_ago=5)
    reserve_row(run_id, agent="data", age_s=1)                    # reserved after the latest renewal
    observed["open_in_live_lease"] = timeline(c, run_id)["in_flight"]
    assert [x["agent"] for x in observed["open_in_live_lease"]] == ["data"]

    for status in ("settled", "released", "unknown"):            # success / HTTP error / timeout
        db.q("UPDATE platform.budget_reservations SET status = %s WHERE run_id = %s", (status, run_id))
        observed[status] = timeline(c, run_id)["in_flight"]
        assert observed[status] == [], status
    db.q("UPDATE platform.budget_reservations SET status = 'reserved' WHERE run_id = %s", (run_id,))

    set_lease(run_id, expired=True)                               # worker crashed: lease lapsed
    observed["expired_lease"] = timeline(c, run_id)["in_flight"]
    set_lease(run_id)                                             # no lease at all
    observed["no_lease"] = timeline(c, run_id)["in_flight"]

    db.q("DELETE FROM platform.budget_reservations WHERE run_id = %s", (run_id,))
    reserve_row(run_id, agent="campaign", age_s=120)              # left behind by a crashed earlier worker...
    set_lease(run_id, renewed_s_ago=10)                           # ...after which a new worker renewed the lease
    observed["abandoned_before_renewal"] = timeline(c, run_id)["in_flight"]

    ev.observe(**{k: len(v) for k, v in observed.items()})
    assert observed["expired_lease"] == observed["no_lease"] == observed["abandoned_before_renewal"] == []


@pytest.mark.eval_case("API-020")
def test_in_flight_tracks_a_real_held_call_and_clears(ev):
    """End to end through the real gateway: a held model call is in flight, then clears."""
    holder = {}

    def gw_factory():
        model = ScriptedModel(s.happy_path())
        holder["gate"] = model.hold(agent="data")
        return model.gateway()

    app = create_app(settings(execute_inline=False, live_enabled=True, live_gateway_factory=gw_factory))
    c = TestClient(app)
    run_id = c.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH).json()["run_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not timeline(c, run_id)["in_flight"]:
        time.sleep(0.05)
    during = timeline(c, run_id)["in_flight"]
    holder["gate"].set()
    app.state.executor.join()
    after = timeline(c, run_id)["in_flight"]
    ev.observe(during=[x["agent"] for x in during], after=len(after))
    assert [x["agent"] for x in during] == ["data"] and after == []
    assert c.get(f"/api/runs/{run_id}").json()["status"] == "awaiting_approval"


@pytest.mark.eval_case("API-020")
@pytest.mark.parametrize("failure", [500, "timeout"])
def test_in_flight_clears_after_failed_attempts(failure, ev):
    def gw_factory():
        model = ScriptedModel(s.happy_path())
        model.fail(failure, times=10, agent="planner")
        return model.gateway()

    c = client(live_enabled=True, live_gateway_factory=gw_factory)
    run_id = c.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH).json()["run_id"]
    t = timeline(c, run_id)
    statuses = [r["status"] for r in db.q("SELECT status FROM platform.budget_reservations WHERE run_id = %s", (run_id,))]
    ev.observe(reservation_statuses=statuses)
    assert c.get(f"/api/runs/{run_id}").json()["status"] == "failed"
    assert t["in_flight"] == [] and "reserved" not in statuses
    assert any(i["type"] == "retry" for i in t["items"])


@pytest.mark.eval_case("API-021")
def test_contact_details_redacted(ev):
    c = client()
    run_id = simulated(c)
    db.q("""INSERT INTO platform.tool_calls (run_id, agent, tool, input, output, is_error, latency_ms)
            VALUES (%s, 'data', 'run_sql', %s, %s, true, 3)""",
         (run_id, db.jsonb({"sql": "SELECT customer_id FROM warehouse.customers WHERE email = 'jane.doe@corp.example'"}),
          'Error: invalid input syntax for type integer: "+1-555-0199" (on 2026-12-01)'))
    db.q("""INSERT INTO platform.run_events (run_id, source, agent, kind, message)
            VALUES (%s, 'orchestrator', 'data', 'think', %s)""",
         (run_id, "I will look up (555) 123-4567 and ops@corp.example next."))
    state = orchestrator.get_run(run_id)["state"]
    state["audience"]["rationale"] = "Includes vip@corp.example explicitly."
    db.q("UPDATE platform.runs SET state = %s WHERE run_id = %s", (db.jsonb(state), run_id))

    body = c.get(f"/api/runs/{run_id}/timeline").text + c.get(f"/api/runs/{run_id}").text
    planted = ("jane.doe@corp.example", "+1-555-0199", "(555) 123-4567", "ops@corp.example", "vip@corp.example")
    leaked = [x for x in planted if x in body]
    ev.observe(leaked=leaked, redactions=body.count("[redacted"))
    assert leaked == []
    assert "[redacted email]" in body and "[redacted phone]" in body
    assert "2026-12-01" in body and run_id in body             # dates and ids untouched
