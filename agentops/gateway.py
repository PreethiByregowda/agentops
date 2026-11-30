"""LLM gateway: the single choke point for every model call on the platform.

Responsibilities (things product teams should never re-implement per agent):
  - budget reservation: worst-case cost is reserved atomically BEFORE a request is sent,
    reconciled to actual usage after, and released on failure
  - retries owned by the gateway (SDK retries disabled) so every attempt is recorded
    with its failure category, delay and outcome
  - cost attribution per run / agent / model, persisted for dashboards
  - server-side refusal fallback and prompt caching on the agent transcript
"""
import json
import random
import time
import uuid
from decimal import ROUND_UP, Decimal

import anthropic

from . import config, db

FALLBACK_BETA = "server-side-fallback-2026-07-01"
PER_MILLION = Decimal(1_000_000)
CACHE_WRITE_MULTIPLIER = Decimal("1.25")

RETRYABLE = {"rate_limit", "overloaded", "server_error", "timeout", "connection"}
# Failures where the request may have reached the model and been billed.
POSSIBLY_BILLED = {"timeout", "connection"}


class BudgetExceeded(Exception):
    pass


class ModelRefused(Exception):
    pass


def cost_of(model: str, usage) -> Decimal:
    inp, out, cache_read = config.PRICING.get(model, config.PRICING[config.MODEL])
    cache_write = Decimal(usage.cache_creation_input_tokens or 0)
    return (
        Decimal(usage.input_tokens) * inp / PER_MILLION
        + cache_write * inp * CACHE_WRITE_MULTIPLIER / PER_MILLION
        + Decimal(usage.cache_read_input_tokens or 0) * cache_read / PER_MILLION
        + Decimal(usage.output_tokens) * out / PER_MILLION
    )


def worst_case_prices() -> tuple[Decimal, Decimal]:
    """Highest input/output price of any model that might serve the call.

    With server-side fallback enabled the serving model is chosen by the API, so the
    reservation assumes the most expensive model in the pricing table.
    """
    return (max(p[0] for p in config.PRICING.values()), max(p[1] for p in config.PRICING.values()))


def input_token_bound(system: str, messages: list, tools: list) -> int:
    """Upper bound on input tokens: one token never encodes less than one UTF-8 byte,
    so the serialized request length bounds the token count; a fixed overhead covers
    the API's tool-use system prompt."""
    payload = json.dumps({"system": system, "messages": messages, "tools": tools}, ensure_ascii=False, default=str)
    return len(payload.encode("utf-8")) + config.INPUT_OVERHEAD_TOKENS


def reservation_cost(input_tokens: int, output_tokens: int) -> Decimal:
    in_price, out_price = worst_case_prices()
    cost = (Decimal(input_tokens) * in_price * CACHE_WRITE_MULTIPLIER + Decimal(output_tokens) * out_price) / PER_MILLION
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)


def committed_spend(run_id) -> Decimal:
    """Settled actuals + open reservations + possibly-billed (unknown) attempts."""
    row = db.q1(
        """SELECT coalesce(sum(CASE WHEN status IN ('reserved', 'unknown') THEN reserved_usd
                                     WHEN status = 'settled' THEN actual_usd ELSE 0 END), 0) AS c
           FROM platform.budget_reservations WHERE run_id = %s""", (run_id,))
    return Decimal(row["c"])


def run_spend(run_id) -> Decimal:
    """Billed cost of completed responses (what dashboards report as spend)."""
    row = db.q1("SELECT coalesce(sum(cost_usd), 0) AS spent FROM platform.llm_calls WHERE run_id = %s", (run_id,))
    return Decimal(row["spent"])


# ---------------------------------------------------------------------------
# Budget ledger
# ---------------------------------------------------------------------------
def reserve(run_id, call_id, attempt: int, agent: str, input_tokens: int, max_tokens: int) -> tuple[int, int]:
    """Atomically reserve worst-case cost. Returns (reservation_id, granted_max_tokens).

    The run row is locked for the duration, so concurrent calls on the same run
    serialize here and can never jointly reserve more than the budget.
    """
    _, out_price = worst_case_prices()
    with db.platform().transaction():
        run = db.q1("SELECT budget_usd FROM platform.runs WHERE run_id = %s FOR UPDATE", (run_id,))
        budget = Decimal(run["budget_usd"])
        remaining = budget - committed_spend(run_id)  # read after the lock: sees all committed reservations

        granted = max_tokens
        if reservation_cost(input_tokens, granted) > remaining:
            input_cost = reservation_cost(input_tokens, 0)
            affordable = int((remaining - input_cost) * PER_MILLION / out_price) if remaining > input_cost else 0
            granted = min(max_tokens, affordable)
            while granted > 0 and reservation_cost(input_tokens, granted) > remaining:  # rounding guard
                granted -= 1
            if granted < config.MIN_OUTPUT_TOKENS:
                raise BudgetExceeded(
                    f"run budget ${budget}: ${max(remaining, Decimal(0)):.6f} left, "
                    f"cannot reserve a call with >= {config.MIN_OUTPUT_TOKENS} output tokens")
        amount = reservation_cost(input_tokens, granted)
        row = db.q1(
            """INSERT INTO platform.budget_reservations
               (run_id, call_id, attempt, agent, max_tokens, reserved_usd, status)
               VALUES (%s,%s,%s,%s,%s,%s,'reserved') RETURNING id""",
            (run_id, call_id, attempt, agent, granted, amount))
    return row["id"], granted


def settle(reservation_id: int, actual: Decimal) -> bool:
    """Reconcile to actual cost; the unused remainder is released. Returns True on overrun."""
    row = db.q1(
        """UPDATE platform.budget_reservations
           SET status = 'settled', actual_usd = %s, overrun = %s > reserved_usd, finished_at = now()
           WHERE id = %s AND status = 'reserved' RETURNING overrun""",
        (actual, actual, reservation_id))
    return bool(row and row["overrun"])


def release(reservation_id: int, possibly_billed: bool) -> None:
    db.q("""UPDATE platform.budget_reservations SET status = %s, finished_at = now()
            WHERE id = %s AND status = 'reserved'""",
         ("unknown" if possibly_billed else "released", reservation_id))


# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------
def classify(exc: Exception) -> tuple[str, int | None]:
    if isinstance(exc, anthropic.APITimeoutError):  # subclass of APIConnectionError: check first
        return "timeout", None
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection", None
    if isinstance(exc, anthropic.APIStatusError):
        s = exc.status_code
        if s == 429:
            return "rate_limit", s
        if s == 529:
            return "overloaded", s
        if s == 408:
            return "timeout", s
        if s >= 500 or s == 409:
            return "server_error", s
        return "client_error", s
    return "client_error", None


def retry_after_seconds(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    if response is None:
        return None
    headers = response.headers
    try:
        if "retry-after-ms" in headers:
            return float(headers["retry-after-ms"]) / 1000
        if "retry-after" in headers:
            return float(headers["retry-after"])
    except ValueError:
        return None
    return None


class Gateway:
    def __init__(self, client: anthropic.Anthropic | None = None, *, max_attempts: int | None = None,
                 retry_base_delay: float | None = None, sleep=time.sleep):
        # The gateway owns retries; the SDK must not retry underneath it (that would hide
        # attempts and let possibly-billed timeouts go unaccounted).
        base = client or anthropic.Anthropic()
        self.client = base.with_options(max_retries=0)
        self.max_attempts = max_attempts or config.MAX_ATTEMPTS
        self.retry_base_delay = config.RETRY_BASE_DELAY_S if retry_base_delay is None else retry_base_delay
        self.sleep = sleep

    def _delay(self, attempt: int, exc: Exception) -> float:
        hinted = retry_after_seconds(exc)
        if hinted is not None and hinted >= 0:
            return min(hinted, config.RETRY_MAX_DELAY_S)
        return min(self.retry_base_delay * 2 ** (attempt - 1), config.RETRY_MAX_DELAY_S) * random.uniform(0.8, 1.0)

    def _record_attempt(self, *, run_id, call_id, attempt, agent, outcome, category=None, status=None,
                        delay_s=None, will_retry=False, latency_ms=0, request_id=None, error=None):
        db.q(
            """INSERT INTO platform.llm_attempts
               (run_id, call_id, attempt, agent, provider, model, outcome, failure_category, http_status,
                retry_delay_ms, will_retry, latency_ms, request_id, error)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id, call_id, attempt, agent, config.PROVIDER, config.MODEL, outcome, category, status,
             None if delay_s is None else int(delay_s * 1000), will_retry, latency_ms, request_id,
             None if error is None else str(error)[:500]))

    def call(self, *, run_id, agent: str, system: str, messages: list, tools: list,
             effort: str = "medium", max_tokens: int | None = None):
        requested = min(max_tokens or config.MAX_OUTPUT_TOKENS, config.MAX_OUTPUT_TOKENS)
        input_tokens = input_token_bound(system, messages, tools)
        call_id = str(uuid.uuid4())

        for attempt in range(1, self.max_attempts + 1):
            reservation_id, granted = reserve(run_id, call_id, attempt, agent, input_tokens, requested)
            started = time.monotonic()
            try:
                resp = self.client.beta.messages.create(
                    model=config.MODEL,
                    max_tokens=granted,
                    system=system,
                    messages=messages,
                    tools=tools,
                    output_config={"effort": effort},
                    cache_control={"type": "ephemeral"},
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                )
            except anthropic.APIError as e:
                latency_ms = int((time.monotonic() - started) * 1000)
                category, status = classify(e)
                release(reservation_id, possibly_billed=category in POSSIBLY_BILLED)
                will_retry = category in RETRYABLE and attempt < self.max_attempts
                delay = self._delay(attempt, e) if will_retry else None
                self._record_attempt(run_id=run_id, call_id=call_id, attempt=attempt, agent=agent, outcome="error",
                                     category=category, status=status, delay_s=delay, will_retry=will_retry,
                                     latency_ms=latency_ms, request_id=getattr(e, "request_id", None), error=e)
                if not will_retry:
                    raise
                self.sleep(delay)
                continue
            except BaseException:
                # Anything unexpected (incl. KeyboardInterrupt): we can't know whether it was billed.
                release(reservation_id, possibly_billed=True)
                raise

            latency_ms = int((time.monotonic() - started) * 1000)
            cost = cost_of(resp.model, resp.usage)
            settle(reservation_id, cost)  # overrun is flagged on the ledger row
            refused = resp.stop_reason == "refusal"
            self._record_attempt(run_id=run_id, call_id=call_id, attempt=attempt, agent=agent,
                                 outcome="refusal" if refused else "success",
                                 category="refusal" if refused else None, latency_ms=latency_ms,
                                 request_id=resp._request_id)
            db.q(
                """INSERT INTO platform.llm_calls
                   (run_id, agent, model, input_tokens, output_tokens, cache_read_tokens,
                    cost_usd, latency_ms, stop_reason, request_id, call_id, attempts)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (run_id, agent, resp.model, resp.usage.input_tokens, resp.usage.output_tokens,
                 resp.usage.cache_read_input_tokens or 0, cost, latency_ms, resp.stop_reason,
                 resp._request_id, call_id, attempt),
            )
            if refused:
                # Safety refusals are final: never retried (the API's server-side fallback already ran).
                raise ModelRefused(f"{agent}: model declined ({getattr(resp.stop_details, 'category', None)})")
            return resp
        raise AssertionError("unreachable")  # loop always returns or raises
