"""HTTP API (F0). Deterministic: simulated runs use the scripted model, executions run
inline unless a test exercises background threads explicitly. No real model calls.

Some tests enable *live* mode with a scripted gateway injected through
Settings.live_gateway_factory, to exercise the live code path (auth, daily cap) offline.
Those runs are labeled 'live' in the throwaway test database only.
"""
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from agentops import db, orchestrator
from agentops.api import events
from agentops.api.app import create_app
from agentops.api.auth import hash_code
from agentops.api.settings import Limit, Settings, parse_access_codes
from evals import dataset as d
from evals import scenarios as s
from evals.framework import audience_ids
from evals.scripted import ScriptedModel

CODE, OTHER = "tester-code-0123456789abcdef", "reviewer-code-abcdefghijklmn"
AUTH, AUTH2 = {"Authorization": f"Bearer {CODE}"}, {"Authorization": f"Bearer {OTHER}"}
SYSTEM_PROMPT_SNIPPETS = ["You are the planning agent", "You are the data agent", "careful analytics engineer"]


def settings(**overrides) -> Settings:
    base = dict(access_codes={"tester": hash_code(CODE), "reviewer-2": hash_code(OTHER)},
                simulation_step_delay_s=0, execute_inline=True, trust_proxy=True)
    base.update(overrides)
    return Settings(**base)


def client(**overrides) -> TestClient:
    return TestClient(create_app(settings(**overrides)))


def live_settings(**overrides):
    return dict(live_enabled=True, live_gateway_factory=lambda: ScriptedModel(s.happy_path()).gateway(), **overrides)


def approve(c: TestClient, run_id, headers=AUTH, **extra):
    """Approve exactly the content currently shown (F3: expected_content_hash is required)."""
    content_hash = c.get(f"/api/runs/{run_id}").json()["content_hash"]
    return c.post(f"/api/runs/{run_id}/approve", json={"expected_content_hash": content_hash, **extra}, headers=headers)


def simulated(c: TestClient, scenario="approve", headers=AUTH):
    r = c.post("/api/runs", json={"mode": "simulated", "scenario": scenario}, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()["run_id"]


def runs_count() -> int:
    return db.q1("SELECT count(*) AS n FROM platform.runs")["n"]


@pytest.mark.eval_case("API-001")
def test_public_reads(ev):
    c = client()
    assert c.get("/api/health").json() == {"status": "ok"}
    cfg = c.get("/api/config").json()
    assert cfg["live_enabled"] is False and cfg["auth_configured"] is True
    assert cfg["demo_goal"] == d.WINBACK_GOAL and set(cfg["scenarios"]) == {"approve", "policy_block", "revise"}
    assert c.get("/api/runs").json() == []
    assert c.get(f"/api/runs/{uuid.uuid4()}").status_code == 404
    assert c.get("/api/runs/not-a-uuid").status_code == 422
    run_id = simulated(c)
    for path in ("", "/timeline", "/costs"):
        assert c.get(f"/api/runs/{run_id}{path}").status_code == 200   # anonymous
    ev.observe(listed=len(c.get("/api/runs").json()))


@pytest.mark.eval_case("API-002")
def test_mutations_require_auth(ev):
    c = client()
    body = {"mode": "simulated"}
    bad = [None, {"Authorization": "Bearer wrong-code"}, {"Authorization": f"Basic {CODE}"},
           {"Authorization": "Bearer "}, {"Authorization": CODE}]
    for h in bad:
        r = c.post("/api/runs", json=body, headers=h or {})
        assert r.status_code == 401 and r.headers.get("www-authenticate") == "Bearer", (h, r.text)
    run_id = simulated(c)
    for path in ("approve", "reject", "activate", "resume"):
        assert c.post(f"/api/runs/{run_id}/{path}").status_code == 401
    assert c.get("/api/whoami").status_code == 401
    assert c.get("/api/whoami", headers=AUTH).json() == {"principal": "access:tester"}

    closed = client(access_codes={})
    assert closed.post("/api/runs", json=body, headers=AUTH).status_code == 503
    assert runs_count() == 1
    with pytest.raises(ValueError):
        parse_access_codes("tester=not-a-hash")
    ev.observe(rejected_credential_shapes=len(bad))


@pytest.mark.eval_case("API-003")
def test_simulated_run_end_to_end(ev):
    c = client()
    run_id = simulated(c)
    run = c.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "awaiting_approval" and run["execution_mode"] == "simulated" and run["simulated"]
    assert run["scenario"] == "approve" and run["created_by"] == "access:tester"
    assert run["plan"]["channels"] == ["email"] and run["audience"]["name"].startswith("simulated_")
    assert len(run["campaigns"]) == 1 and run["reviews"][0]["decision"] == "approve"
    assert run["policy"]["violations"] == [] and run["approval"] is None and run["sync"] is None

    timeline = c.get(f"/api/runs/{run_id}/timeline").json()
    types = {i["type"] for i in timeline["items"]}
    summaries = " | ".join(i["summary"] for i in timeline["items"])
    assert {"event", "llm_call", "tool_call"} <= types
    assert "run created (simulated, scenario approve)" in summaries and "execution started" in summaries
    assert "validated" in summaries and "APPROVE" in summaries     # persisted orchestrator emit() events
    assert c.get(f"/api/runs/{run_id}/costs").json()["cost_basis"] == "synthetic"

    run = approve(c, run_id, note="looks good").json()
    assert run["approval"]["decided_by"] == "access:tester" and run["approval"]["matches_current_content"]
    run = c.post(f"/api/runs/{run_id}/activate", headers=AUTH).json()
    gold = len(audience_ids(d.GOLD_WINBACK_SQL))
    ev.observe(status=run["status"], synced=run["sync"]["added"], timeline_items=len(timeline["items"]))
    ev.workflow_outcome("activated", run["status"])
    assert run["status"] == "activated" and run["sync"]["added"] == gold and run["sync"]["destination"] == "mock_crm"


@pytest.mark.eval_case("API-004")
def test_decided_by_is_the_authenticated_identity(ev):
    c = client()
    run_id = simulated(c)
    spoof = approve(c, run_id, decided_by="mallory", note="x")
    assert spoof.status_code == 422
    assert db.q1("SELECT count(*) AS n FROM platform.approvals")["n"] == 0
    run = approve(c, run_id, headers=AUTH2).json()
    assert run["approval"]["decided_by"] == "access:reviewer-2"
    assert db.q1("SELECT decided_by FROM platform.approvals")["decided_by"] == "access:reviewer-2"

    other = simulated(c)
    run = c.post(f"/api/runs/{other}/reject", json={"reason": "not now"}, headers=AUTH).json()
    ev.observe(reject_status=run["status"])
    assert run["status"] == "rejected" and run["approval"]["decided_by"] == "access:tester"
    assert c.post(f"/api/runs/{other}/activate", headers=AUTH).status_code == 409


@pytest.mark.eval_case("API-005")
def test_no_sensitive_data_in_responses(monkeypatch, ev):
    # The data agent first previews real contact columns, so the stored tool output DOES contain
    # names/emails/phones (emails & phones masked by the platform, names not). None may reach the API.
    probe = "SELECT customer_id, first_name, email, phone FROM warehouse.customers WHERE phone IS NOT NULL LIMIT 20"
    from agentops.api import simulation
    from evals.scripted import tool
    original = simulation.scripts

    def with_probe(scenario):
        scr = original(scenario)
        scr["data"] = [scr["data"][0], [tool("run_sql", sql=probe)], *scr["data"][1:]]
        return scr

    monkeypatch.setattr(simulation, "scripts", with_probe)
    c = client()
    run_id = simulated(c)
    approve(c, run_id)
    c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    bodies = "\n".join(c.get(p).text for p in (
        "/api/runs", f"/api/runs/{run_id}", f"/api/runs/{run_id}/timeline", f"/api/runs/{run_id}/costs", "/api/config"))

    # Values that DO exist in the stored preview rows must not reach the API.
    preview = json.loads(db.q1("""SELECT output FROM platform.tool_calls WHERE run_id = %s AND tool = 'run_sql'
                                  AND input->>'sql' LIKE '%%first_name%%'""", (run_id,))["output"])
    first_names = {row["first_name"] for row in preview["preview"]}
    assert first_names and all(r["email"] == "<redacted>" for r in preview["preview"])  # stored, masked
    leaked = [n for n in first_names if f'"{n}"' in bodies or f" {n} " in bodies]
    forbidden = ["@example.com", "+1-555-", '"preview"', '"messages"', '"system"', "lease_owner", "lease_expires",
                 CODE, OTHER, hash_code(CODE), "reserved_usd", *SYSTEM_PROMPT_SNIPPETS]
    # F3 exposes exactly one full content hash: the top-level `content_hash` of the run's *current* content
    # (approvals must echo it). It must be the SHA-256 of content already in the response; stored approval
    # hashes stay truncated to a 12-char prefix.
    detail = c.get(f"/api/runs/{run_id}").json()
    assert detail["content_hash"] == orchestrator.content_hash(orchestrator.get_run(run_id)["state"])
    assert all(len(d["content_hash_prefix"]) == 12 for d in detail["decisions"])
    assert bodies.count(detail["content_hash"]) == 1
    found = [f for f in forbidden if f in bodies]
    ev.observe(leaked_first_names=leaked, forbidden_found=found, bytes_checked=len(bodies))
    assert leaked == [] and found == []
    for item in c.get(f"/api/runs/{run_id}/timeline").json()["items"]:
        if item["tool"] == "run_sql" and item["status"] == "ok":
            assert set(item["detail"]) == {"total_rows"}


@pytest.mark.eval_case("API-006")
def test_policy_block_reported(ev):
    c = client()
    run_id = simulated(c, "policy_block")
    run = c.get(f"/api/runs/{run_id}").json()
    ev.observe(status=run["status"], violations=run["policy"]["violations"])
    ev.workflow_outcome("blocked", run["status"])
    assert run["status"] == "blocked" and "policy gate" in run["error"]
    assert any("consent" in v for v in run["policy"]["violations"])
    assert approve(c, run_id).status_code == 409


@pytest.mark.eval_case("API-007")
def test_revision_loop_exposed(ev):
    c = client()
    run = c.get(f"/api/runs/{simulated(c, 'revise')}").json()
    ev.workflow_outcome("awaiting_approval", run["status"])
    assert run["status"] == "awaiting_approval"
    assert [x["revision"] for x in run["campaigns"]] == [0, 1] and [x["decision"] for x in run["reviews"]] == ["revise", "approve"]


@pytest.mark.eval_case("API-008")
def test_live_disabled_by_default(ev):
    c = client()
    r = c.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH)
    assert r.status_code == 403 and runs_count() == 0
    assert c.post("/api/runs", json={"mode": "live"}, headers=AUTH).status_code == 422          # goal required
    assert c.post("/api/runs", json={"mode": "simulated", "goal": "x"}, headers=AUTH).status_code == 422
    os.environ.pop("AGENTOPS_LIVE_ENABLED", None)
    assert Settings.from_env().live_enabled is False


@pytest.mark.eval_case("API-009")
def test_daily_live_cap(ev):
    c = client(**live_settings(daily_live_cap_usd=Decimal("2.50"), run_budget_usd=Decimal("1.00")))
    codes = [c.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH).status_code for _ in range(3)]
    assert codes == [202, 202, 429]
    assert c.post("/api/runs", json={"mode": "simulated"}, headers=AUTH).status_code == 202   # cap is live-only
    assert c.get("/api/config").json()["daily_live_allocated_usd"] == 2.0

    # Concurrency: room for exactly 3 more live runs; 8 simultaneous creates.
    db.q("TRUNCATE platform.runs RESTART IDENTITY CASCADE")
    c2 = client(**live_settings(daily_live_cap_usd=Decimal("3.00"), run_budget_usd=Decimal("1.00"),
                                max_concurrent_executions=10, mutation_limit=Limit(100, 60),
                                run_creation_limit=Limit(100, 3600)))
    barrier, statuses = threading.Barrier(8), []

    def worker():
        barrier.wait()
        statuses.append(c2.post("/api/runs", json={"mode": "live", "goal": d.WINBACK_GOAL}, headers=AUTH).status_code)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    allocated = db.q1("SELECT sum(budget_usd) AS s, count(*) AS n FROM platform.runs WHERE execution_mode = 'live'")
    ev.observe(statuses=sorted(statuses), allocated=float(allocated["s"]))
    assert sorted(statuses) == [202] * 3 + [429] * 5
    assert allocated["n"] == 3 and allocated["s"] <= Decimal("3.00")


@pytest.mark.eval_case("API-010")
def test_rate_limits(ev):
    c = client(read_limit=Limit(3, 60))
    ip_a, ip_b = {"X-Forwarded-For": "203.0.113.1"}, {"X-Forwarded-For": "203.0.113.2"}
    assert [c.get("/api/runs", headers=ip_a).status_code for _ in range(4)] == [200, 200, 200, 429]
    r = c.get("/api/runs", headers=ip_a)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert c.get("/api/runs", headers=ip_b).status_code == 200      # per-IP

    m = client(mutation_limit=Limit(2, 60))
    assert [m.get("/api/whoami", headers={**AUTH, **ip_a}).status_code for _ in range(3)] == [200, 200, 429]

    cr = client(run_creation_limit=Limit(1, 3600))
    assert [cr.post("/api/runs", json={"mode": "simulated"}, headers={**AUTH, **ip_a}).status_code
            for _ in range(2)] == [202, 429]

    lock = client(auth_failure_limit=Limit(3, 600))
    assert [lock.get("/api/whoami", headers=ip_a).status_code for _ in range(5)] == [401] * 5  # anonymous: no lockout
    wrong = {"Authorization": "Bearer nope", **ip_a}
    assert [lock.get("/api/whoami", headers=wrong).status_code for _ in range(3)] == [401, 401, 401]
    assert lock.get("/api/whoami", headers={**AUTH, **ip_a}).status_code == 429   # locked out, even with a valid code
    assert lock.get("/api/whoami", headers={**AUTH, **ip_b}).status_code == 200

    untrusted = client(read_limit=Limit(2, 60), trust_proxy=False)
    spoofed = [untrusted.get("/api/runs", headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code for i in range(3)]
    ev.observe(spoofed_xff_statuses=spoofed)
    assert spoofed == [200, 200, 429]   # rotating X-Forwarded-For doesn't help when the proxy isn't trusted


@pytest.mark.eval_case("API-011")
def test_execution_mode_persisted_and_immutable(ev):
    c = client()
    run_id = simulated(c)
    assert db.q1("SELECT execution_mode FROM platform.runs WHERE run_id = %s", (run_id,))["execution_mode"] == "simulated"
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        db.q("UPDATE platform.runs SET execution_mode = 'live' WHERE run_id = %s", (run_id,))

    cli_run = orchestrator.create_run("created outside the API")        # e.g. CLI
    detail = c.get(f"/api/runs/{cli_run}").json()
    assert detail["execution_mode"] == "unknown" and detail["simulated"] is False
    assert c.get(f"/api/runs/{cli_run}/costs").json()["cost_basis"] == "unknown"
    for path in ("resume", "approve", "activate"):
        body = {"expected_content_hash": "0" * 64} if path == "approve" else None
        assert c.post(f"/api/runs/{cli_run}/{path}", json=body, headers=AUTH).status_code == 409
    ev.observe(cli_mode=detail["execution_mode"])


@pytest.mark.eval_case("API-012")
def test_event_persistence_failure_is_isolated(monkeypatch, ev):
    def broken():
        raise psycopg.OperationalError("event store down")

    monkeypatch.setattr(events, "_conn", broken)
    c = client()
    run_id = simulated(c)
    run = c.get(f"/api/runs/{run_id}").json()
    calls = db.q1("SELECT count(*) AS n FROM platform.llm_calls WHERE run_id = %s", (run_id,))["n"]
    ev.observe(status=run["status"], llm_calls=calls)
    assert run["status"] == "awaiting_approval" and calls == 8
    assert db.q1("SELECT count(*) AS n FROM platform.run_events")["n"] == 0


@pytest.mark.eval_case("API-013")
def test_background_execution_and_capacity(ev):
    app = create_app(settings(execute_inline=False, simulation_step_delay_s=0.2, max_concurrent_executions=1))
    c = TestClient(app)
    started = time.monotonic()
    r = c.post("/api/runs", json={"mode": "simulated"}, headers=AUTH)
    returned_after = time.monotonic() - started
    assert r.status_code == 202 and returned_after < 1.0          # did not wait for 8 paced model calls
    busy = c.post("/api/runs", json={"mode": "simulated"}, headers=AUTH)
    assert busy.status_code == 503 and runs_count() == 1           # no orphaned run created
    run_id = r.json()["run_id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and c.get(f"/api/runs/{run_id}").json()["status"] == "running":
        time.sleep(0.1)
    app.state.executor.join()
    ev.observe(returned_after_s=round(returned_after, 3))
    assert c.get(f"/api/runs/{run_id}").json()["status"] == "awaiting_approval"
    assert c.post("/api/runs", json={"mode": "simulated"}, headers=AUTH).status_code == 202  # slot released
    app.state.executor.join()


@pytest.mark.eval_case("API-014")
def test_resume_semantics(ev):
    c = client(run_budget_usd=Decimal("0.01"))      # too small for any call -> BudgetExceeded
    run_id = simulated(c)
    run = c.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "failed" and "BudgetExceeded" in run["error"]
    db.q("UPDATE platform.runs SET budget_usd = 1.00 WHERE run_id = %s", (run_id,))
    assert c.post(f"/api/runs/{run_id}/resume", headers=AUTH).status_code == 202
    run = c.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "awaiting_approval" and run["execution_mode"] == "simulated"
    assert c.post(f"/api/runs/{run_id}/resume", headers=AUTH).status_code == 409      # not resumable now

    other = simulated(client(run_budget_usd=Decimal("0.01")))
    db.q("""UPDATE platform.runs SET lease_owner = 'someone', lease_expires_at = now() + interval '1 hour'
            WHERE run_id = %s""", (other,))
    assert c.post(f"/api/runs/{other}/resume", headers=AUTH).status_code == 409       # executing elsewhere
    ev.observe(resumed_status=run["status"])


@pytest.mark.eval_case("API-015")
def test_activation_conflicts(ev):
    c = client()
    run_id = simulated(c)
    assert c.post(f"/api/runs/{run_id}/activate", headers=AUTH).status_code == 409    # not approved
    approve(c, run_id)
    state = orchestrator.get_run(run_id)["state"]
    state["final"]["campaign"]["subject"] = "edited after approval"
    db.q("UPDATE platform.runs SET state = %s WHERE run_id = %s", (db.jsonb(state), run_id))
    assert c.get(f"/api/runs/{run_id}").json()["approval"]["matches_current_content"] is False
    r = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    assert r.status_code == 409 and "changed after approval" in r.json()["detail"]
    assert c.get(f"/api/runs/{run_id}").json()["status"] == "awaiting_approval"
    approve(c, run_id)
    assert c.post(f"/api/runs/{run_id}/activate", headers=AUTH).status_code == 200
    second = c.post(f"/api/runs/{run_id}/activate", headers=AUTH)
    ev.observe(second_activation=second.status_code)
    assert second.status_code == 409


@pytest.mark.eval_case("API-016")
def test_cli_still_works(ev):
    run_id = simulated(client())
    r = subprocess.run([sys.executable, "-m", "agentops", "runs"], capture_output=True, text=True,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8", "COLUMNS": "200"}, timeout=60)
    ev.observe(exit_code=r.returncode)
    assert r.returncode == 0, r.stderr
    assert run_id[:20] in r.stdout and "awaiting_approval" in r.stdout
