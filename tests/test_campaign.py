import copy
import json

import pytest

from agentops import tools
from evals import dataset as d
from evals import scenarios as s
from evals.framework import leaked_pii, tool_calls
from evals.scripted import tool


def campaign(**changes) -> dict:
    c = copy.deepcopy(d.VALID_CAMPAIGN)
    c.update(changes)
    return c


def variants(n: int) -> list[dict]:
    return [{"name": f"V{i}", "body": f"Hi {{{{first_name}}}}, offer {i}."} for i in range(n)]


@pytest.mark.eval_case("CAMP-001")
@pytest.mark.parametrize("n", [2, 3])
def test_two_or_three_variants_accepted(n, run_flow, ev):
    c = campaign(variants=variants(n))
    assert tools.validate_campaign(c, ["email"]) == c
    run, _ = run_flow(s.happy_path(campaign=s.campaign_turns(c)))
    ev.observe(variants=n, status=run["status"])
    assert len(run["state"]["campaign"]["variants"]) == n
    assert run["status"] == "awaiting_approval", run["error"]


@pytest.mark.eval_case("CAMP-002")
def test_wrong_variant_count_rejected_then_corrected(run_flow, ev):
    script = [
        [tool("get_audience_profile")],
        [tool("submit_campaign", **campaign(variants=variants(1)))],
        [tool("submit_campaign", **campaign(variants=variants(4)))],
        [tool("submit_campaign", **d.VALID_CAMPAIGN)],
    ]
    run, _ = run_flow(s.happy_path(campaign=script))
    submits = [c for c in tool_calls(run["run_id"], "campaign") if c["tool"] == "submit_campaign"]
    ev.observe(errors=[c["output"] for c in submits if c["is_error"]])
    assert [c["is_error"] for c in submits] == [True, True, False]
    assert "got 1" in submits[0]["output"] and "got 4" in submits[1]["output"]
    assert run["status"] == "awaiting_approval"


@pytest.mark.eval_case("CAMP-003")
@pytest.mark.parametrize("text", d.CASES["CAMP-003"].input["pii"])
@pytest.mark.parametrize("where", ["subject", "body"])
def test_contact_details_in_copy_rejected(text, where, ev):
    c = campaign()
    if where == "subject":
        c["subject"] = text
    else:
        c["variants"][0]["body"] = text
    with pytest.raises(tools.ToolInputError, match="contact details"):
        tools.validate_campaign(c, ["email"])


@pytest.mark.eval_case("CAMP-004")
@pytest.mark.parametrize("tag,allowed", [("{{first_name}}", True), ("{{ first_name }}", True),
                                         ("{{email}}", False), ("{{phone}}", False), ("{{customer_id}}", False)])
def test_merge_tag_allowlist(tag, allowed, ev):
    c = campaign()
    c["variants"][0]["body"] = f"Hi {tag}, welcome back."
    if allowed:
        tools.validate_campaign(c, ["email"])
    else:
        with pytest.raises(tools.ToolInputError, match="Merge tags"):
            tools.validate_campaign(c, ["email"])


@pytest.mark.eval_case("CAMP-005")
def test_channel_must_come_from_plan(ev):
    with pytest.raises(tools.ToolInputError, match="not in the plan"):
        tools.validate_campaign(campaign(channel="sms"), ["email"])
    tools.validate_campaign(campaign(channel="sms"), ["email", "sms"])


@pytest.mark.eval_case("CAMP-006")
def test_campaign_agent_receives_audience_context(run_flow, ev):
    run, model = run_flow(s.happy_path())
    audience = run["state"]["audience"]
    first = model.requests_for("campaign")[0]["messages"][0]["content"]
    assert audience["name"] in first and f"{audience['size']} customers" in first
    assert d.VALID_PLAN["objective"] in first

    profile_call = next(c for c in tool_calls(run["run_id"], "campaign") if c["tool"] == "get_audience_profile")
    profile = json.loads(profile_call["output"])
    ev.observe(profile_size=profile["size"], audience_size=audience["size"])
    assert profile["size"] == audience["size"]
    assert not leaked_pii(profile_call["output"])
    assert set(profile) == {"size", "top_countries", "plan_tiers", "top_categories",
                            "avg_lifetime_value_usd", "avg_days_since_last_order"}


@pytest.mark.eval_case("CAMP-007")
@pytest.mark.parametrize("text", ["Send 2026-12-02 09:00-11:00", "Orders over $100 ship free", "Save 15% today",
                                  "Order #20261129 confirmed", "Top 3 picks for 2026"])
def test_pii_detector_no_false_positives(text, ev):
    assert not tools.contains_pii(text)


@pytest.mark.eval_case("CAMP-008")
@pytest.mark.parametrize("bad,match", [
    (campaign(subject="  "), "subject"),
    (campaign(variants=[{"name": "A", "body": "Hi"}, {"name": "A", "body": "Hello"}]), "unique"),
    (campaign(variants=[{"name": "A", "body": "Hi"}, {"name": "B", "body": " "}]), "bodies"),
], ids=["blank_subject", "duplicate_names", "blank_body"])
def test_required_fields_enforced(bad, match, ev):
    with pytest.raises(tools.ToolInputError, match=match):
        tools.validate_campaign(bad, ["email"])
