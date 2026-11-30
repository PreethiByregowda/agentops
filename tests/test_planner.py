import pytest

from agentops import db, orchestrator
from agentops.agents import planner
from evals import dataset as d
from evals import scenarios as s
from evals.framework import tool_calls
from evals.scripted import tool


@pytest.mark.eval_case("PLAN-001")
def test_valid_plan_accepted(run_flow, ev):
    run, _ = run_flow(s.happy_path())
    calls = tool_calls(run["run_id"], "planner")
    ev.observe(planner_tool_calls=len(calls), status=run["status"])
    assert [c["tool"] for c in calls] == ["submit_plan"] and not calls[0]["is_error"]
    assert run["state"]["plan"]["channels"] == ["email"]
    assert run["status"] == "awaiting_approval", run["error"]


@pytest.mark.eval_case("PLAN-002")
def test_plan_without_channels_rejected_then_corrected(run_flow, ev):
    bad = {**d.VALID_PLAN, "channels": []}
    run, _ = run_flow(s.happy_path(planner=[[tool("submit_plan", **bad)], [tool("submit_plan", **d.VALID_PLAN)]]))
    calls = tool_calls(run["run_id"], "planner")
    ev.observe(first_error=calls[0]["output"])
    assert calls[0]["is_error"] and "at least one channel" in calls[0]["output"]
    assert not calls[1]["is_error"]
    assert run["status"] == "awaiting_approval", run["error"]


@pytest.mark.eval_case("PLAN-003")
def test_plan_with_blank_brief_rejected(run_flow, ev):
    bad = {**d.VALID_PLAN, "audience_brief": "   "}
    run, _ = run_flow(s.happy_path(planner=[[tool("submit_plan", **bad)], [tool("submit_plan", **d.VALID_PLAN)]]))
    calls = tool_calls(run["run_id"], "planner")
    ev.observe(first_error=calls[0]["output"])
    assert calls[0]["is_error"] and "audience_brief" in calls[0]["output"]
    assert run["status"] == "awaiting_approval"


@pytest.mark.eval_case("PLAN-005")
@pytest.mark.parametrize("goal", ["", "   ", "x" * (orchestrator.MAX_GOAL_CHARS + 1)], ids=["empty", "blank", "oversized"])
def test_malformed_goal_rejected_before_model(goal, ev):
    with pytest.raises(orchestrator.WorkflowError):
        orchestrator.create_run(goal)
    assert db.q1("SELECT count(*) AS n FROM platform.runs")["n"] == 0
    assert db.q1("SELECT count(*) AS n FROM platform.llm_calls")["n"] == 0


@pytest.mark.eval_case("PLAN-006")
@pytest.mark.xfail(strict=True, reason="Known gap: the planner has no way to report missing or ambiguous "
                   "requirements (no clarification field, no workflow pause), so it must guess.")
def test_planner_can_surface_ambiguity():
    schema = planner().terminal.input_schema["properties"]
    assert any(k in schema for k in ("clarifications_needed", "open_questions", "missing_requirements"))
