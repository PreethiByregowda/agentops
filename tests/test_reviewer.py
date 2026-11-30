import pytest

from agentops import db, tools
from evals import dataset as d
from evals import scenarios as s
from evals.scripted import tool

REVISE = {"decision": "revise", "issues": ["Subject line is too pushy"], "summary": "Tone needs work."}
BLOCK = {"decision": "block", "issues": ["Audience definition does not match the plan"], "summary": "Wrong audience."}
REVISED = {**d.VALID_CAMPAIGN, "subject": "Something new for you, {{first_name}}"}


@pytest.mark.eval_case("REV-001")
def test_approved_campaign_waits_for_human(run_flow, ev):
    run, _ = run_flow(s.happy_path())
    ev.workflow_outcome("awaiting_approval", run["status"])
    assert run["status"] == "awaiting_approval"
    assert db.q1("SELECT count(*) AS n FROM platform.syncs")["n"] == 0
    assert db.q1("SELECT count(*) AS n FROM platform.audience_members")["n"] == 0


@pytest.mark.eval_case("REV-002")
def test_policy_gate_overrides_reviewer_approval(run_flow, events, ev):
    run, _ = run_flow(s.happy_path(data=s.data_turns(sql=d.NO_CONSENT_WINBACK_SQL)))
    ev.workflow_outcome("blocked", run["status"])
    ev.observe(error=run["error"])
    assert run["state"]["review"]["decision"] == "approve"   # the reviewer agent was wrong...
    assert run["status"] == "blocked"                         # ...and the platform still blocked it
    assert "lack marketing consent" in run["error"]
    assert any(kind == "denied" and "overrode reviewer" in msg for _, kind, msg in events)


@pytest.mark.eval_case("REV-003")
def test_revise_triggers_one_revision_with_feedback(run_flow, ev):
    run, model = run_flow(s.happy_path(
        campaign=[s.campaign_turns(), s.campaign_turns(REVISED)],
        reviewer=[s.review_turns(REVISE), s.review_turns()],
    ))
    ev.workflow_outcome("awaiting_approval", run["status"])
    revision_task = [r for r in model.requests_for("campaign") if r["_turn"] == 0][1]["messages"][0]["content"]
    assert "Subject line is too pushy" in revision_task
    assert run["state"]["campaign.r1"]["subject"] == REVISED["subject"]
    assert run["state"]["final"]["campaign"]["subject"] == REVISED["subject"]
    assert run["status"] == "awaiting_approval", run["error"]


@pytest.mark.eval_case("REV-004")
def test_revision_limit_blocks(run_flow, ev):
    run, model = run_flow(s.happy_path(
        campaign=[s.campaign_turns(), s.campaign_turns(REVISED)],
        reviewer=[s.review_turns(REVISE), s.review_turns(REVISE)],
    ))
    ev.workflow_outcome("blocked", run["status"])
    assert run["status"] == "blocked"
    assert len([r for r in model.requests_for("campaign") if r["_turn"] == 0]) == 2  # original + 1 revision


@pytest.mark.eval_case("REV-005")
def test_block_verdict_blocks(run_flow, ev):
    run, _ = run_flow(s.happy_path(reviewer=s.review_turns(BLOCK)))
    ev.workflow_outcome("blocked", run["status"])
    assert run["status"] == "blocked" and "does not match the plan" in run["error"]


@pytest.mark.eval_case("REV-006")
def test_policy_check_counts_match_ground_truth(ev):
    sql = d.NO_CONSENT_WINBACK_SQL
    checks = tools.policy_checks(sql, d.VALID_CAMPAIGN)
    expected_opt_out = db.q1(f"""SELECT count(*) AS n FROM warehouse.customers c
                                 JOIN (SELECT DISTINCT customer_id FROM ({sql}) q) a USING (customer_id)
                                 WHERE NOT c.marketing_opt_in""")["n"]
    expected_unsub = db.q1(f"""SELECT count(DISTINCT e.customer_id) AS n FROM warehouse.email_events e
                               JOIN (SELECT DISTINCT customer_id FROM ({sql}) q) a USING (customer_id)
                               WHERE e.event_type = 'unsubscribe'""")["n"]
    ev.observe(opt_out=checks["members_without_marketing_opt_in"], unsubscribed=checks["members_who_unsubscribed"])
    assert expected_opt_out > 0 and expected_unsub > 0, "fixture must contain violations"
    assert checks["members_without_marketing_opt_in"] == expected_opt_out
    assert checks["members_who_unsubscribed"] == expected_unsub
    assert not checks["pii_detected_in_copy"]

    clean = tools.policy_checks(d.GOLD_WINBACK_SQL, d.VALID_CAMPAIGN)
    assert tools.hard_violations(clean, "email") == []
