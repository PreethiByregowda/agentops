"""Budget reservation: the platform must never authorize a call it can't pay for."""
import threading
import time
from decimal import ROUND_DOWN, ROUND_UP, Decimal

import pytest

from agentops import config, db, orchestrator
from agentops.agents import planner
from agentops.gateway import (BudgetExceeded, committed_spend, input_token_bound, reservation_cost,
                              worst_case_prices)
from evals import dataset as d
from evals.scripted import Reply, ScriptedModel, tool

SYSTEM = "You are a test agent."
MESSAGES = [{"role": "user", "content": "Plan something."}]


def tools_spec():
    return [planner().terminal.spec()]


def replies(n):
    """n independent single-turn planner conversations."""
    return {"planner": [[[tool("submit_plan", **d.VALID_PLAN)]] for _ in range(n)]}


def call(gw, run_id, max_tokens=None):
    return gw.call(run_id=run_id, agent="planner", system=SYSTEM, messages=MESSAGES, tools=tools_spec(),
                   max_tokens=max_tokens)


def bound() -> int:
    return input_token_bound(SYSTEM, MESSAGES, tools_spec())


def ledger(run_id):
    return db.q("SELECT * FROM platform.budget_reservations WHERE run_id = %s ORDER BY id", (run_id,))


def new_run(ev, budget) -> str:
    return ev.track(orchestrator.create_run("budget eval", Decimal(budget)))


@pytest.mark.eval_case("BUD-001")
def test_reserve_then_reconcile(ev):
    run_id = new_run(ev, "1.00")
    model = ScriptedModel(replies(1))
    call(model.gateway(), run_id)
    [row] = ledger(run_id)
    billed = db.q1("SELECT cost_usd FROM platform.llm_calls WHERE run_id = %s", (run_id,))["cost_usd"]
    ev.observe(reserved=float(row["reserved_usd"]), actual=float(row["actual_usd"]))
    assert row["reserved_usd"] == reservation_cost(bound(), config.MAX_OUTPUT_TOKENS)
    assert row["status"] == "settled" and row["actual_usd"] == billed
    assert row["actual_usd"] <= row["reserved_usd"] and not row["overrun"]
    assert committed_spend(run_id) == billed  # the unused part of the reservation was released


@pytest.mark.eval_case("BUD-002")
def test_concurrent_calls_share_one_budget(ev):
    per_call = reservation_cost(bound(), config.MAX_OUTPUT_TOKENS)
    _, out_price = worst_case_prices()
    # Room for exactly 3 full reservations; the leftover can't cover the input bound + MIN tokens.
    leftover = reservation_cost(bound(), 0) + Decimal(config.MIN_OUTPUT_TOKENS // 2) * out_price / Decimal(1_000_000)
    budget = (per_call * 3 + leftover).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    run_id = new_run(ev, budget)
    model = ScriptedModel(replies(10))
    gate = model.hold()
    outcomes, lock = [], threading.Lock()

    def worker():
        try:
            call(model.gateway(), run_id)
            result = "ok"
        except BudgetExceeded:
            result = "refused"
        finally:
            db.close()
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not (model.in_flight == 3 and outcomes.count("refused") == 7):
        time.sleep(0.01)
    peak_reserved = Decimal(db.q1("""SELECT coalesce(sum(reserved_usd), 0) AS s FROM platform.budget_reservations
                                     WHERE run_id = %s AND status = 'reserved'""", (run_id,))["s"])
    held = model.in_flight
    gate.set()
    for t in threads:
        t.join(timeout=30)

    ev.observe(budget=float(budget), peak_reserved=float(peak_reserved), held=held, outcomes=sorted(outcomes))
    assert held == 3 and outcomes.count("ok") == 3 and outcomes.count("refused") == 7
    assert peak_reserved <= budget
    assert len(model.requests) == 3                    # refused calls never reached the API
    assert committed_spend(run_id) <= budget


@pytest.mark.eval_case("BUD-003")
def test_max_tokens_lowered_to_fit_then_refused(ev):
    # Budgets are stored as NUMERIC(10,4), so derive them at 4 dp, rounding DOWN.
    budget = reservation_cost(bound(), 2000).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    run_id = new_run(ev, budget)
    expected = max(n for n in range(config.MIN_OUTPUT_TOKENS, config.MAX_OUTPUT_TOKENS)
                   if reservation_cost(bound(), n) <= budget)
    model = ScriptedModel(replies(2))
    call(model.gateway(), run_id)
    granted = model.requests[0]["max_tokens"]
    assert granted == expected and config.MIN_OUTPUT_TOKENS <= granted < config.MAX_OUTPUT_TOKENS
    assert ledger(run_id)[0]["max_tokens"] == granted
    assert ledger(run_id)[0]["reserved_usd"] <= budget

    # Less than input bound + MIN_OUTPUT_TOKENS: nothing may be sent.
    tight = reservation_cost(bound(), config.MIN_OUTPUT_TOKENS).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    if reservation_cost(bound(), config.MIN_OUTPUT_TOKENS) == tight:
        tight -= Decimal("0.0001")
    run2 = new_run(ev, tight)
    with pytest.raises(BudgetExceeded):
        call(model.gateway(), run2)
    ev.observe(granted=granted, budget=float(budget), requests=len(model.requests))
    assert len(model.requests) == 1 and ledger(run2) == []


@pytest.mark.eval_case("BUD-004")
@pytest.mark.parametrize("status,retries", [(400, 0), (500, 2)])
def test_failed_requests_release_reservation(status, retries, ev):
    run_id = new_run(ev, "1.00")
    model = ScriptedModel(replies(1))
    model.fail(status, times=10)
    with pytest.raises(Exception):
        call(model.gateway(), run_id)
    rows = ledger(run_id)
    ev.observe(statuses=[r["status"] for r in rows])
    assert len(rows) == retries + 1 and all(r["status"] == "released" for r in rows)
    assert committed_spend(run_id) == 0


@pytest.mark.eval_case("BUD-005")
def test_timeout_reservation_counts_as_possibly_billed(ev):
    run_id = new_run(ev, "1.00")
    model = ScriptedModel(replies(1))
    model.fail("timeout", times=1)
    call(model.gateway(), run_id)
    first, second = ledger(run_id)
    billed = db.q1("SELECT sum(cost_usd) AS c, count(*) AS n FROM platform.llm_calls WHERE run_id = %s", (run_id,))
    ev.observe(first=first["status"], second=second["status"], committed=float(committed_spend(run_id)))
    assert first["status"] == "unknown" and second["status"] == "settled"
    assert committed_spend(run_id) == first["reserved_usd"] + second["actual_usd"]
    assert billed["n"] == 1 and billed["c"] == second["actual_usd"]   # no double-counted cost


@pytest.mark.eval_case("BUD-006")
def test_overrun_detected_and_blocks(ev):
    granted = config.MAX_OUTPUT_TOKENS
    # Room for TWO full reservations, so the second call is refused only if the overrun counts.
    budget = (reservation_cost(bound(), granted) * 2).quantize(Decimal("0.0001"), rounding=ROUND_UP)
    run_id = new_run(ev, budget)
    # Impossible in practice (output > max_tokens) - simulates a pricing/estimate bug.
    huge = Reply([tool("submit_plan", **d.VALID_PLAN)], usage={"output_tokens": granted * 4, "input_tokens": 10})
    model = ScriptedModel({"planner": [[huge], [[tool("submit_plan", **d.VALID_PLAN)]]]})
    call(model.gateway(), run_id)
    [row] = ledger(run_id)
    ev.observe(reserved=float(row["reserved_usd"]), actual=float(row["actual_usd"]), budget=float(budget))
    assert row["overrun"] and row["actual_usd"] > budget > row["reserved_usd"]
    assert committed_spend(run_id) == row["actual_usd"]   # the ledger counts what was billed, not what was reserved
    with pytest.raises(BudgetExceeded):
        call(model.gateway(), run_id)
    assert len(model.requests) == 1


@pytest.mark.eval_case("BUD-007")
def test_output_tokens_capped(ev):
    run_id = new_run(ev, "5.00")
    model = ScriptedModel(replies(1))
    call(model.gateway(), run_id, max_tokens=config.MAX_OUTPUT_TOKENS * 10)
    assert model.requests[0]["max_tokens"] == config.MAX_OUTPUT_TOKENS
