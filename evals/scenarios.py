"""Reusable scripted trajectories for common workflow shapes."""
import copy

from . import dataset as d
from .scripted import tool


def plan_turns(plan=None):
    return [[tool("submit_plan", **(plan or d.VALID_PLAN))]]


def data_turns(sql=d.GOLD_WINBACK_SQL, name="lapsed_openers_winback"):
    return [
        [tool("describe_schema")],
        [tool("run_sql", sql=sql)],
        [tool("submit_audience", name=name, sql=sql, rationale="Lapsed 90d+, engaged in last 30d, consented.")],
    ]


def campaign_turns(campaign=None):
    return [[tool("get_audience_profile")], [tool("submit_campaign", **(campaign or d.VALID_CAMPAIGN))]]


def review_turns(review=None):
    return [[tool("run_policy_checks")], [tool("submit_review", **(review or d.VALID_REVIEW))]]


def happy_path(**overrides) -> dict:
    scripts = {
        "planner": plan_turns(),
        "data": data_turns(),
        "campaign": campaign_turns(),
        "reviewer": review_turns(),
    }
    scripts.update(overrides)
    return copy.deepcopy(scripts)
