import pytest

from agentops import db, orchestrator
from evals import dataset as d
from evals import scenarios as s
from evals.framework import audience_ids, audience_overlap, llm_calls


@pytest.mark.eval_case("FLOW-001")
def test_happy_path_end_to_end(run_flow, ev, emit):
    run, model = run_flow(s.happy_path())
    ev.workflow_outcome("awaiting_approval", run["status"])
    assert run["status"] == "awaiting_approval", run["error"]

    orchestrator.decide(run["run_id"], True, by="eval-suite")
    run = orchestrator.activate(run["run_id"], emit)
    ev.workflow_outcome("activated", run["status"])
    assert run["status"] == "activated"

    sync = db.q1("SELECT * FROM platform.syncs WHERE run_id = %s", (run["run_id"],))
    gold = len(audience_ids(d.GOLD_WINBACK_SQL))
    ev.observe(synced=sync["added"], gold_size=gold)
    assert sync["added"] == gold and sync["removed"] == 0
    assert db.q1("SELECT count(*) AS n FROM platform.audience_members")["n"] == gold


@pytest.mark.eval_case("PLAN-004")
def test_stage_dependency_ordering(run_flow, ev):
    run, model = run_flow(s.happy_path())
    assert run["status"] == "awaiting_approval", run["error"]

    order = []
    for c in llm_calls(run["run_id"]):
        if not order or order[-1] != c["agent"]:
            order.append(c["agent"])
    ev.observe(agent_order=order)
    assert order == ["planner", "data", "campaign", "reviewer"]

    # Each stage is given the previous stage's output.
    data_task = model.requests_for("data")[0]["messages"][0]["content"]
    assert d.VALID_PLAN["audience_brief"] in data_task
    campaign_task = model.requests_for("campaign")[0]["messages"][0]["content"]
    assert "lapsed_openers_winback" in campaign_task
    review_task = model.requests_for("reviewer")[0]["messages"][0]["content"]
    assert d.VALID_CAMPAIGN["subject"] in review_task and "warehouse.customers" in review_task


@pytest.mark.eval_case("DATA-001")
def test_data_agent_audience_matches_ground_truth(run_flow, ev):
    run, _ = run_flow(s.happy_path())
    overlap = audience_overlap(run["state"]["audience"]["sql"], d.GOLD_WINBACK_SQL)
    ev.observe(**overlap)
    assert overlap["precision"] == 1.0 and overlap["recall"] == 1.0
    assert run["state"]["audience"]["size"] == overlap["gold_size"] > 0
