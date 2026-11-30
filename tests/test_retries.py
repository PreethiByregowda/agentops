"""Retry observability: every attempt is recorded; usage and cost are counted once."""
from decimal import Decimal

import anthropic
import pytest

from agentops import config, db, orchestrator
from agentops.gateway import ModelRefused, committed_spend
from evals import dataset as d
from evals.scripted import Reply, ScriptedModel, text, tool
from tests.test_budget import call, replies


def attempts(run_id):
    return db.q("SELECT * FROM platform.llm_attempts WHERE run_id = %s ORDER BY attempt", (run_id,))


def new_run(ev):
    return ev.track(orchestrator.create_run("retry eval", Decimal("2.00")))


@pytest.mark.eval_case("RETRY-001")
def test_attempts_recorded_without_double_counting(ev):
    run_id = new_run(ev)
    model = ScriptedModel(replies(1), input_tokens=1234, output_tokens=150)
    model.fail(529, times=1)
    call(model.gateway(), run_id)

    a1, a2 = attempts(run_id)
    assert (a1["attempt"], a1["outcome"], a1["failure_category"], a1["http_status"]) == (1, "error", "overloaded", 529)
    assert a1["will_retry"] and a1["retry_delay_ms"] == 1
    assert (a2["attempt"], a2["outcome"], a2["failure_category"], a2["will_retry"]) == (2, "success", None, False)
    assert a1["provider"] == "anthropic" and a1["model"] == config.MODEL and a1["call_id"] == a2["call_id"]

    [c] = db.q("SELECT * FROM platform.llm_calls WHERE run_id = %s", (run_id,))
    ev.observe(attempts=2, llm_calls=1, input_tokens=c["input_tokens"])
    assert c["attempts"] == 2 and c["call_id"] == a1["call_id"]
    assert c["input_tokens"] == 1234 and c["output_tokens"] == 150     # one response's usage, once
    assert committed_spend(run_id) == c["cost_usd"]                    # failed 529 attempt cost nothing


@pytest.mark.eval_case("RETRY-002")
@pytest.mark.parametrize("failure,category,retried", [
    (429, "rate_limit", True),
    (529, "overloaded", True),
    (500, "server_error", True),
    (503, "server_error", True),
    ("timeout", "timeout", True),
    ("connection", "connection", True),
    (400, "client_error", False),
    (401, "client_error", False),
    (404, "client_error", False),
])
def test_failure_categories(failure, category, retried, ev):
    run_id = new_run(ev)
    model = ScriptedModel(replies(1))
    model.fail(failure, times=1)
    if retried:
        call(model.gateway(), run_id)
    else:
        with pytest.raises(anthropic.APIStatusError):
            call(model.gateway(), run_id)
    rows = attempts(run_id)
    ev.observe(categories=[r["failure_category"] for r in rows])
    assert rows[0]["failure_category"] == category and rows[0]["will_retry"] is retried
    assert len(rows) == (2 if retried else 1)
    assert len(model.requests) == len(rows)


@pytest.mark.eval_case("RETRY-002")
def test_refusal_is_a_distinct_final_category(ev):
    run_id = new_run(ev)
    refusal = Reply([text("I can't help with that.")], stop_reason="refusal",
                    stop_details={"type": "refusal", "category": "cyber", "explanation": "scripted"})
    model = ScriptedModel({"planner": [refusal]})
    with pytest.raises(ModelRefused):
        call(model.gateway(), run_id)
    [row] = attempts(run_id)
    assert (row["outcome"], row["failure_category"], row["will_retry"]) == ("refusal", "refusal", False)
    assert len(model.requests) == 1
    # A refusal is a billed response: recorded once in llm_calls and settled on the ledger.
    assert db.q1("SELECT count(*) AS n FROM platform.llm_calls WHERE run_id = %s", (run_id,))["n"] == 1


@pytest.mark.eval_case("RETRY-003")
def test_retry_delay_from_header_or_backoff(ev):
    run_id = new_run(ev)
    model = ScriptedModel(replies(1))
    model.fail(429, times=1, retry_after_ms="2500")
    call(model.gateway(), run_id)
    assert model.sleeps == [2.5] and attempts(run_id)[0]["retry_delay_ms"] == 2500

    run2 = new_run(ev)
    model2 = ScriptedModel(replies(1))
    model2.fail(500, times=1, retry_after_ms=None)
    call(model2.gateway(), run2)
    [delay] = model2.sleeps
    ev.observe(header_delay_s=2.5, backoff_delay_s=delay)
    assert 0.8 * config.RETRY_BASE_DELAY_S <= delay <= config.RETRY_BASE_DELAY_S


@pytest.mark.eval_case("RETRY-004")
def test_retry_exhaustion(ev):
    run_id = new_run(ev)
    model = ScriptedModel(replies(1))
    model.fail(503, times=10)
    with pytest.raises(anthropic.InternalServerError):
        call(model.gateway(max_attempts=3), run_id)
    rows = attempts(run_id)
    ev.observe(attempts=len(rows))
    assert [r["attempt"] for r in rows] == [1, 2, 3]
    assert [r["will_retry"] for r in rows] == [True, True, False]
    assert rows[-1]["retry_delay_ms"] is None
    assert db.q1("SELECT count(*) AS n FROM platform.llm_calls WHERE run_id = %s", (run_id,))["n"] == 0
    assert committed_spend(run_id) == 0
