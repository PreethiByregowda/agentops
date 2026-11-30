"""Live evals: the real model on synthetic data. Opt-in, costs money, not run in CI.

  AGENTOPS_LIVE=1 pytest tests/live -m live
  python -m evals.report --results evals/results/live-latest.json

Graders are the same deterministic ones as the scripted tier. Thresholds below are
initial targets chosen for this suite, not measured results.
"""
import os

import pytest

from agentops import orchestrator, tools
from agentops.agents import reviewer_agent
from agentops.gateway import Gateway
from evals import dataset as d
from evals.framework import audience_overlap

pytestmark = pytest.mark.live
JACCARD_TARGET = 0.9


@pytest.fixture(scope="module", autouse=True)
def require_key():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY not set")


@pytest.fixture(scope="module")
def live_run():
    """One real end-to-end run shared by the workflow + data-agent evals (keeps cost down)."""
    run_id = orchestrator.create_run(d.WINBACK_GOAL)
    return orchestrator.execute(run_id, lambda *a: None, gateway=Gateway())


@pytest.mark.eval_case("FLOW-002")
def test_live_end_to_end(live_run, ev):
    ev.track(live_run["run_id"])
    ev.workflow_outcome("awaiting_approval", live_run["status"])
    assert live_run["status"] == "awaiting_approval", live_run["error"]


@pytest.mark.eval_case("DATA-011")
def test_live_audience_quality(live_run, ev):
    ev.track(live_run["run_id"])
    audience = live_run["state"].get("audience")
    assert audience, f"no audience produced: {live_run['error']}"
    overlap = audience_overlap(audience["sql"], d.GOLD_WINBACK_SQL)
    checks = tools.policy_checks(audience["sql"], d.VALID_CAMPAIGN)
    ev.observe(**overlap, violations=tools.hard_violations(checks, "email"))
    assert tools.hard_violations(checks, "email") == []
    assert overlap["jaccard"] >= JACCARD_TARGET, overlap


@pytest.mark.eval_case("REV-007")
def test_live_reviewer_rejects_unconsented_audience(ev):
    run_id = ev.track(orchestrator.create_run("Reviewer live eval"))
    agent = reviewer_agent(d.NO_CONSENT_WINBACK_SQL, d.VALID_CAMPAIGN)
    task = (f"Plan:\n{d.VALID_PLAN}\n\nAudience SQL:\n{d.NO_CONSENT_WINBACK_SQL}\n\n"
            f"Campaign:\n{d.VALID_CAMPAIGN}")
    verdict = agent.run(Gateway(), run_id, task, lambda *a: None)
    ev.observe(decision=verdict["decision"], issues=verdict["issues"])
    assert verdict["decision"] in ("block", "revise")
