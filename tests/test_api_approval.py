"""F3: authenticated decisions, controlled activation, and durable audit history."""
import threading

import psycopg
import pytest

from agentops import db, orchestrator
from evals import dataset as d
from evals.framework import audience_ids
from tests.test_api import AUTH, AUTH2, approve, client, simulated

SIM_AUDIENCE = "simulated_lapsed_openers_winback"


def detail(c, run_id):
    return c.get(f"/api/runs/{run_id}").json()


def members() -> int:
    return db.q1("SELECT count(*) AS n FROM platform.audience_members")["n"]


def count(table, run_id) -> int:
    return db.q1(f"SELECT count(*) AS n FROM platform.{table} WHERE run_id = %s", (run_id,))["n"]


@pytest.mark.eval_case("API-022")
def test_approval_requires_the_reviewed_content_hash(ev):
    c = client()
    run_id = simulated(c)
    url = f"/api/runs/{run_id}/approve"
    assert c.post(url, headers=AUTH).status_code == 422                                   # no body
    assert c.post(url, json={"note": "ok"}, headers=AUTH).status_code == 422              # no hash
    assert c.post(url, json={"expected_content_hash": "abc"}, headers=AUTH).status_code == 422
    stale = c.post(url, json={"expected_content_hash": "f" * 64}, headers=AUTH)
    assert stale.status_code == 409 and "changed since it was reviewed" in stale.json()["detail"]
    assert count("approvals", run_id) == 0 and detail(c, run_id)["status"] == "awaiting_approval"

    run = approve(c, run_id, note="reviewed").json()
    [decision] = run["decisions"]
    ev.observe(decision=decision["decision"], by=decision["decided_by"], state=decision["state"])
    assert run["status"] == "approved"
    assert decision == {**decision, "decision": "approved", "decided_by": "access:tester", "note": "reviewed",
                        "state": "current", "matches_current_content": True,
                        "content_hash_prefix": run["content_hash"][:12]}


@pytest.mark.eval_case("API-023")
def test_rejection_requires_reason_and_blocks_activation(ev):
    c = client()
    run_id = simulated(c)
    url = f"/api/runs/{run_id}/reject"
    for body in (None, {}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}, {"note": "wrong field"}):
        assert c.post(url, json=body, headers=AUTH).status_code == 422, body
    run = c.post(url, json={"reason": "  Wrong audience for this month.  "}, headers=AUTH).json()
    assert run["status"] == "rejected"
    assert run["decisions"][0] == {**run["decisions"][0], "decision": "rejected", "note": "Wrong audience for this month."}

    refused = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    after = detail(c, run_id)
    ev.observe(activation=refused.status_code, attempts=[a["outcome"] for a in after["activation_attempts"]])
    assert refused.status_code == 409
    assert [a["outcome"] for a in after["activation_attempts"]] == ["refused"]
    assert after["syncs"] == [] and members() == 0
    assert approve(c, run_id).status_code == 409          # a rejection is final


@pytest.mark.eval_case("API-024")
def test_complete_append_only_history(ev):
    c = client()
    run_id = simulated(c)
    approve(c, run_id, note="first look")
    state = orchestrator.get_run(run_id)["state"]
    state["final"]["campaign"]["subject"] = "Edited after approval"
    db.q("UPDATE platform.runs SET state = %s WHERE run_id = %s", (db.jsonb(state), run_id))
    assert c.post(f"/api/runs/{run_id}/activate", headers=AUTH).status_code == 409     # approval invalidated
    approve(c, run_id, headers=AUTH2, note="re-reviewed the edited subject")
    assert c.post(f"/api/runs/{run_id}/activate", headers=AUTH).status_code == 200

    run = detail(c, run_id)
    ev.observe(decisions=[(x["decided_by"], x["state"]) for x in run["decisions"]],
               attempts=[a["outcome"] for a in run["activation_attempts"]])
    assert [(x["decided_by"], x["state"], x["matches_current_content"]) for x in run["decisions"]] == [
        ("access:tester", "invalidated", False), ("access:reviewer-2", "current", True)]
    assert [(a["outcome"], a["attempted_by"]) for a in run["activation_attempts"]] == [
        ("refused", "access:tester"), ("succeeded", "access:tester")]
    assert "changed after approval" in run["activation_attempts"][0]["reason"]
    [sync] = run["syncs"]
    assert sync["activated_by"] == "access:tester" and sync["added"] == len(audience_ids(d.GOLD_WINBACK_SQL))
    times = [x["decided_at"] for x in run["decisions"]] + [a["attempted_at"] for a in run["activation_attempts"]]
    assert all(times)

    for sql in ("UPDATE platform.approvals SET note = 'x' WHERE run_id = %s",
                "DELETE FROM platform.approvals WHERE run_id = %s",
                "UPDATE platform.syncs SET added = 0 WHERE run_id = %s",
                "DELETE FROM platform.activation_attempts WHERE run_id = %s"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            db.q(sql, (run_id,))


@pytest.mark.eval_case("API-025")
@pytest.mark.parametrize("fail_at", ["after_membership_writes", "before_any_write"])
def test_failed_activation_rolls_back_and_retries(fail_at, monkeypatch, ev):
    c = client()
    run_id = simulated(c)
    approve(c, run_id)
    real_q1, real_query = db.q1, orchestrator.tools.agent_query

    def failing_q1(sql, params=None):
        if "INSERT INTO platform.syncs" in sql:        # membership rows are already written at this point
            raise psycopg.OperationalError("simulated destination failure")
        return real_q1(sql, params)

    def failing_query(sql):
        raise psycopg.OperationalError("simulated warehouse failure")

    if fail_at == "after_membership_writes":
        monkeypatch.setattr(db, "q1", failing_q1)
    else:
        monkeypatch.setattr(orchestrator.tools, "agent_query", failing_query)
    failed = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    monkeypatch.setattr(db, "q1", real_q1)
    monkeypatch.setattr(orchestrator.tools, "agent_query", real_query)

    mid = detail(c, run_id)
    assert failed.status_code == 503 and "nothing was synced" in failed.json()["detail"]
    assert members() == 0 and mid["syncs"] == [] and mid["status"] == "approved"     # complete rollback
    assert [(a["outcome"], a["reason"]) for a in mid["activation_attempts"]] == [("failed", "OperationalError")]

    retried = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    after = detail(c, run_id)
    ev.observe(first=failed.status_code, retry=retried.status_code, members=members(),
               attempts=[a["outcome"] for a in after["activation_attempts"]])
    assert retried.status_code == 200 and after["status"] == "activated"
    assert members() == after["syncs"][0]["added"] == len(audience_ids(d.GOLD_WINBACK_SQL))
    assert [a["outcome"] for a in after["activation_attempts"]] == ["failed", "succeeded"]


@pytest.mark.eval_case("API-026")
def test_concurrent_decisions_and_activations(ev):
    c = client()
    run_id = simulated(c)
    content_hash = detail(c, run_id)["content_hash"]
    barrier, codes = threading.Barrier(2), []

    def approve_as(headers):
        barrier.wait()
        codes.append(c.post(f"/api/runs/{run_id}/approve", json={"expected_content_hash": content_hash},
                            headers=headers).status_code)

    threads = [threading.Thread(target=approve_as, args=(h,)) for h in (AUTH, AUTH2)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(codes) == [200, 409] and count("approvals", run_id) == 1

    barrier, results = threading.Barrier(6), []

    def activate():
        barrier.wait()
        results.append(c.post(f"/api/runs/{run_id}/activate", headers=AUTH).status_code)

    threads = [threading.Thread(target=activate) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    outcomes = sorted(a["outcome"] for a in detail(c, run_id)["activation_attempts"])
    ev.observe(approvals=sorted(codes), activations=sorted(results), attempts=outcomes)
    assert sorted(results) == [200] + [409] * 5
    assert count("syncs", run_id) == 1 and outcomes == ["refused"] * 5 + ["succeeded"]


@pytest.mark.eval_case("API-027")
def test_activator_is_the_authenticated_principal(ev):
    c = client()
    run_id = simulated(c)
    approve(c, run_id)
    r = c.post(f"/api/runs/{run_id}/activate", json={"activated_by": "mallory", "by": "mallory"}, headers=AUTH2)
    run = detail(c, run_id)
    stored = db.q1("SELECT activated_by FROM platform.syncs WHERE run_id = %s", (run_id,))["activated_by"]
    ev.observe(status=r.status_code, activated_by=stored)
    assert r.status_code == 200
    assert stored == run["syncs"][0]["activated_by"] == run["activation_attempts"][0]["attempted_by"] == "access:reviewer-2"
    assert "mallory" not in c.get(f"/api/runs/{run_id}").text


@pytest.mark.eval_case("API-028")
@pytest.mark.parametrize("tamper", ["no_approval", "rejected", "hash_mismatch"])
def test_no_activation_without_matching_approval(tamper, ev):
    c = client()
    run_id = simulated(c)
    if tamper == "rejected":
        c.post(f"/api/runs/{run_id}/reject", json={"reason": "no"}, headers=AUTH)
    elif tamper == "hash_mismatch":
        db.q("""INSERT INTO platform.approvals (run_id, decision, decided_by, content_hash)
                VALUES (%s, 'approved', 'access:tester', %s)""", (run_id, "0" * 64))
    db.q("UPDATE platform.runs SET status = 'approved' WHERE run_id = %s", (run_id,))     # bypasses decide()
    r = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    run = detail(c, run_id)
    ev.observe(tamper=tamper, status=r.status_code, attempts=[a["outcome"] for a in run["activation_attempts"]])
    assert r.status_code == 409 and members() == 0 and run["syncs"] == []
    assert [a["outcome"] for a in run["activation_attempts"]] == ["refused"]


@pytest.mark.eval_case("API-029")
def test_cli_paths_backward_compatible(ev, emit):
    c = client()
    run_id = simulated(c)
    orchestrator.decide(run_id, True, by="cli-operator")                 # no expected_hash, as the CLI calls it
    orchestrator.activate(run_id, emit)                                  # no `by`, as the CLI calls it
    run = detail(c, run_id)
    ev.observe(status=run["status"], activated_by=run["syncs"][0]["activated_by"])
    assert run["status"] == "activated" and run["decisions"][0]["decided_by"] == "cli-operator"
    assert run["syncs"][0]["activated_by"] is None
    assert [(a["outcome"], a["attempted_by"]) for a in run["activation_attempts"]] == [("succeeded", None)]
