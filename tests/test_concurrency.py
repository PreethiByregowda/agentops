"""Concurrency: workflows, activation, leases and approvals under contention.

Determinism: contention is created with barriers (everyone starts together) and the
scripted model's hold gate (requests are held in flight until released). Where a test
needs another session to be *waiting* on a lock, it polls pg_stat_activity rather than
sleeping for a guessed duration.
"""
import threading
import time
from decimal import ROUND_DOWN, Decimal

import psycopg
import pytest

from agentops import config, db, orchestrator
from agentops.gateway import BudgetExceeded, reservation_cost
from evals import dataset as d
from evals import scenarios as s
from evals.framework import audience_ids, llm_calls
from evals.scripted import ScriptedModel
from tests.conftest import ADMIN_URL, TEST_DB
from tests.test_budget import bound, call, replies

REVISE = {"decision": "revise", "issues": ["Tone"], "summary": "Revise tone."}
BLOCK = {"decision": "block", "issues": ["Wrong audience"], "summary": "Block."}


def run_threads(n, target, timeout=60):
    errors = []

    def wrap(i):
        try:
            target(i)
        except Exception as e:  # surfaced to the test
            errors.append(e)
        finally:
            db.close()

    threads = [threading.Thread(target=wrap, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=timeout)
    assert not any(t.is_alive() for t in threads), "thread did not finish"
    return errors


def wait_for(predicate, timeout=20, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def approved_run(ev, emit, scripts=None) -> str:
    model = ScriptedModel(scripts or s.happy_path())
    run_id = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
    run = orchestrator.execute(run_id, emit, gateway=model.gateway())
    assert run["status"] == "awaiting_approval", run["error"]
    orchestrator.decide(run_id, True, by="eval-suite")
    return run_id


@pytest.mark.eval_case("CONC-001")
def test_many_concurrent_workflows(ev, emit):
    variants = [
        (s.happy_path(), "awaiting_approval", 8),
        (s.happy_path(data=s.data_turns(sql=d.NO_CONSENT_WINBACK_SQL)), "blocked", 8),
        (s.happy_path(campaign=[s.campaign_turns(), s.campaign_turns()],
                      reviewer=[s.review_turns(REVISE), s.review_turns()]), "awaiting_approval", 12),
        (s.happy_path(reviewer=s.review_turns(BLOCK)), "blocked", 8),
    ]
    specs = [variants[i % 4] for i in range(8)]
    results = {}

    def worker(i):
        scripts, _, _ = specs[i]
        run_id = ev.track(orchestrator.create_run(f"{d.WINBACK_GOAL} [run {i}]"))
        results[i] = orchestrator.execute(run_id, emit, gateway=ScriptedModel(scripts).gateway())

    assert run_threads(8, worker) == []
    observed = {}
    for i, (_, expected_status, expected_calls) in enumerate(specs):
        run = results[i]
        rid = run["run_id"]
        observed[i] = run["status"]
        assert run["status"] == expected_status, (i, run["error"])
        assert len(llm_calls(rid)) == expected_calls
        # Checkpoints: contiguous turns per agent, no gaps or duplicates.
        for row in db.q("""SELECT agent, array_agg(turn ORDER BY turn) AS turns FROM platform.agent_checkpoints
                           WHERE run_id = %s GROUP BY agent""", (rid,)):
            assert row["turns"] == list(range(len(row["turns"]))), (i, row)
        # No cross-run contamination: the planner transcript carries this run's own goal.
        first = db.q1("""SELECT messages FROM platform.agent_checkpoints
                         WHERE run_id = %s AND agent = 'planner' AND turn = 0""", (rid,))["messages"][0]["content"]
        assert f"[run {i}]" in first
    ev.observe(statuses=observed)


@pytest.mark.eval_case("CONC-002")
def test_simultaneous_activation_single_winner(ev, emit):
    run_id = approved_run(ev, emit)
    barrier = threading.Barrier(8)
    outcomes = []

    def worker(_):
        barrier.wait()
        try:
            orchestrator.activate(run_id, emit)
            outcomes.append("ok")
        except orchestrator.WorkflowError:
            outcomes.append("refused")

    assert run_threads(8, worker) == []
    gold = len(audience_ids(d.GOLD_WINBACK_SQL))
    syncs = db.q("SELECT added FROM platform.syncs WHERE run_id = %s", (run_id,))
    ev.observe(outcomes=sorted(outcomes), syncs=len(syncs))
    assert outcomes.count("ok") == 1 and outcomes.count("refused") == 7
    assert syncs == [{"added": gold}]
    assert db.q1("SELECT count(*) AS n FROM platform.audience_members")["n"] == gold


@pytest.mark.eval_case("CONC-003")
def test_concurrent_syncs_of_same_audience(ev, emit):
    runs = [approved_run(ev, emit), approved_run(ev, emit)]
    barrier = threading.Barrier(2)

    def worker(i):
        barrier.wait()
        orchestrator.activate(runs[i], emit)

    assert run_threads(2, worker) == []
    gold = len(audience_ids(d.GOLD_WINBACK_SQL))
    syncs = db.q("SELECT added, removed, unchanged FROM platform.syncs ORDER BY id")
    ev.observe(syncs=syncs)
    assert sum(r["added"] for r in syncs) == gold          # the second sync saw the first one's rows
    assert sorted(r["unchanged"] for r in syncs) == [0, gold]
    assert db.q1("SELECT count(*) AS n, count(DISTINCT customer_id) AS u FROM platform.audience_members") == \
        {"n": gold, "u": gold}


@pytest.mark.eval_case("CONC-004")
def test_single_executor_per_run(ev, emit):
    run_id = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
    model_a, model_b = ScriptedModel(s.happy_path()), ScriptedModel(s.happy_path())
    gate = model_a.hold()
    result = {}
    t = threading.Thread(target=lambda: (result.setdefault("a", orchestrator.execute(run_id, emit, model_a.gateway())),
                                         db.close()))
    t.start()
    wait_for(lambda: model_a.in_flight == 1, what="worker A in flight")
    with pytest.raises(orchestrator.WorkflowError, match="another worker"):
        orchestrator.execute(run_id, emit, gateway=model_b.gateway())
    gate.set()
    t.join(timeout=60)

    ev.observe(worker_b_requests=len(model_b.requests), llm_calls=len(llm_calls(run_id)))
    assert result["a"]["status"] == "awaiting_approval"
    assert len(model_b.requests) == 0
    assert len(llm_calls(run_id)) == 8
    assert db.q1("""SELECT count(*) - count(DISTINCT (agent, turn)) AS d FROM platform.agent_checkpoints
                    WHERE run_id = %s""", (run_id,))["d"] == 0
    assert orchestrator.get_run(run_id)["lease_owner"] is None   # released at the end


@pytest.mark.eval_case("CONC-005")
def test_lease_expiry_and_fencing(ev, emit):
    # (a) An expired lease (crashed worker) can be taken over.
    run_id = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
    db.q("""UPDATE platform.runs SET status = 'running', lease_owner = 'crashed-worker',
            lease_expires_at = now() - interval '1 second' WHERE run_id = %s""", (run_id,))
    run = orchestrator.execute(run_id, emit, gateway=ScriptedModel(s.happy_path()).gateway())
    assert run["status"] == "awaiting_approval", run["error"]

    # (b) A live foreign lease is respected.
    run2 = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
    db.q("""UPDATE platform.runs SET lease_owner = 'other-worker', lease_expires_at = now() + interval '1 hour'
            WHERE run_id = %s""", (run2,))
    with pytest.raises(orchestrator.WorkflowError, match="another worker"):
        orchestrator.execute(run2, emit, gateway=ScriptedModel(s.happy_path()).gateway())

    # (c) Fencing: worker A's lease is taken over while the (multi-turn) data agent's first
    # call is in flight. Without heartbeat fencing, A would go on to send data turn 2.
    run3 = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
    model = ScriptedModel(s.happy_path())
    gate = model.hold(agent="data")
    result = {}
    t = threading.Thread(target=lambda: (result.setdefault("a", orchestrator.execute(run3, emit, model.gateway())),
                                         db.close()))
    t.start()
    wait_for(lambda: model.in_flight == 1, what="worker A in flight")
    db.q("""UPDATE platform.runs SET lease_owner = 'usurper', lease_expires_at = now() + interval '1 hour'
            WHERE run_id = %s""", (run3,))
    gate.set()
    t.join(timeout=60)
    after = orchestrator.get_run(run3)
    ev.observe(requests_after_takeover=len(model.requests), owner=after["lease_owner"], status=after["status"])
    assert [r["_agent"] for r in model.requests] == ["planner", "data"]   # stopped before data turn 2
    assert after["lease_owner"] == "usurper"            # A did not release someone else's lease
    assert after["status"] == "running" and after["error"] is None   # ...nor mark the run failed
    assert "plan" in after["state"] and "audience" not in after["state"]   # no run-state writes after takeover


@pytest.mark.eval_case("CONC-006")
def test_concurrent_approve_and_reject(ev, emit):
    winners = []
    for _ in range(5):
        model = ScriptedModel(s.happy_path())
        run_id = ev.track(orchestrator.create_run(d.WINBACK_GOAL))
        assert orchestrator.execute(run_id, emit, gateway=model.gateway())["status"] == "awaiting_approval"
        barrier = threading.Barrier(2)
        outcomes = {}

        def worker(i):
            barrier.wait()
            try:
                orchestrator.decide(run_id, i == 0, by=f"reviewer-{i}")
                outcomes[i] = "ok"
            except orchestrator.WorkflowError:
                outcomes[i] = "refused"

        assert run_threads(2, worker) == []
        rows = db.q("SELECT decision FROM platform.approvals WHERE run_id = %s", (run_id,))
        status = orchestrator.get_run(run_id)["status"]
        assert sorted(outcomes.values()) == ["ok", "refused"]
        assert len(rows) == 1 and status == rows[0]["decision"]
        winners.append(rows[0]["decision"])
    ev.observe(winners=winners)


@pytest.mark.eval_case("CONC-007")
def test_approval_integrity_under_concurrent_edit(ev, emit):
    run_id = approved_run(ev, emit)
    test_db = ADMIN_URL.rsplit("/", 1)[0] + f"/{TEST_DB}"
    editor = psycopg.connect(test_db)  # explicit transaction (autocommit off)
    try:
        state = editor.execute("SELECT state FROM platform.runs WHERE run_id = %s FOR UPDATE", (run_id,)).fetchone()[0]
        state["final"]["campaign"]["subject"] = "Edited while activation was waiting"
        editor.execute("UPDATE platform.runs SET state = %s WHERE run_id = %s", (psycopg.types.json.Jsonb(state), run_id))

        result = {}

        def activate():
            try:
                orchestrator.activate(run_id, emit)
                result["outcome"] = "activated"
            except orchestrator.WorkflowError as e:
                result["outcome"] = str(e)
            finally:
                db.close()

        t = threading.Thread(target=activate)
        t.start()
        wait_for(lambda: db.q1("""SELECT count(*) AS n FROM pg_stat_activity
                                  WHERE datname = %s AND wait_event_type = 'Lock'""", (TEST_DB,))["n"] >= 1,
                 what="activation blocked on the run lock")
        editor.commit()
    finally:
        editor.close()
    t.join(timeout=30)
    after = orchestrator.get_run(run_id)
    ev.observe(outcome=result.get("outcome"), status=after["status"])
    assert "changed after approval" in result["outcome"]
    assert after["status"] == "awaiting_approval"
    assert db.q1("SELECT count(*) AS n FROM platform.audience_members")["n"] == 0


@pytest.mark.eval_case("CONC-008")
def test_concurrent_runs_have_isolated_budgets(ev):
    one_call = reservation_cost(bound(), config.MAX_OUTPUT_TOKENS)
    # Leftover after one call can't cover the input bound + MIN_OUTPUT_TOKENS (no clamped 2nd call).
    leftover = reservation_cost(bound(), config.MIN_OUTPUT_TOKENS // 2)
    budget = (one_call + leftover).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    runs = [ev.track(orchestrator.create_run("budget isolation", budget)) for _ in range(2)]
    model = ScriptedModel(replies(4))
    gate = model.hold()
    outcomes = {r: [] for r in runs}
    lock = threading.Lock()

    def worker(i):
        rid = runs[i % 2]
        try:
            call(model.gateway(), rid)
            res = "ok"
        except BudgetExceeded:
            res = "refused"
        with lock:
            outcomes[rid].append(res)

    threads = [threading.Thread(target=lambda i=i: (worker(i), db.close())) for i in range(4)]
    for t in threads:
        t.start()
    wait_for(lambda: model.in_flight == 2 and sum(len(v) for v in outcomes.values()) == 2,
             what="one call per run in flight, one refused per run")
    gate.set()
    for t in threads:
        t.join(timeout=30)
    ev.observe(outcomes={k[:8]: sorted(v) for k, v in outcomes.items()})
    for rid in runs:
        assert sorted(outcomes[rid]) == ["ok", "refused"]
