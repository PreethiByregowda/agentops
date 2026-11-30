"""Simulated execution: the eval suite's scripted model driving the real platform.

Everything except the model is real (gateway, ledger, guardrails, policy gate, approvals,
activation). The model's replies are fixed fixtures, so:
  - the goal is fixed to the demo goal (scripted replies can't respond to custom text),
  - costs are computed from synthetic token counts,
  - audience names are prefixed `simulated_` so simulated syncs never touch live audiences.
"""
import copy
import time

from evals import dataset as d
from evals import scenarios as s
from evals.scripted import ScriptedModel

DEMO_GOAL = d.WINBACK_GOAL
SCENARIOS = {
    "approve": "Reviewer approves; awaits human approval",
    "policy_block": "Audience misses consent filters; the policy gate blocks it",
    "revise": "Reviewer requests one revision, then approves",
}
_REVISED = {**d.VALID_CAMPAIGN, "subject": "Something new for you, {{first_name}}"}
_REVISE = {"decision": "revise", "issues": ["Subject line is too pushy"], "summary": "Tone needs work."}


def _data(sql: str, name: str):
    return copy.deepcopy(s.data_turns(sql=sql, name=name))


def scripts(scenario: str) -> dict:
    if scenario == "approve":
        return s.happy_path(data=_data(d.GOLD_WINBACK_SQL, "simulated_lapsed_openers_winback"))
    if scenario == "policy_block":
        return s.happy_path(data=_data(d.NO_CONSENT_WINBACK_SQL, "simulated_lapsed_openers_all"))
    if scenario == "revise":
        return s.happy_path(data=_data(d.GOLD_WINBACK_SQL, "simulated_lapsed_openers_winback"),
                            campaign=[s.campaign_turns(), s.campaign_turns(_REVISED)],
                            reviewer=[s.review_turns(_REVISE), s.review_turns()])
    raise ValueError(f"unknown scenario {scenario!r}")


class PacedScriptedModel(ScriptedModel):
    """Adds a fixed delay per reply so progress is watchable. Pacing only; no extra activity."""

    def __init__(self, scripts_: dict, delay_s: float):
        super().__init__(scripts_)
        self.delay_s = delay_s

    def _handle(self, request):
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return super()._handle(request)


def gateway(scenario: str, delay_s: float):
    return PacedScriptedModel(scripts(scenario), delay_s).gateway()
