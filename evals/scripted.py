"""Scripted model: a fake Anthropic Messages API at the HTTP layer.

The real `anthropic` SDK, the real Gateway, tools, guardrails and orchestrator all
run unchanged; only the model's replies are scripted. This makes platform behaviour
(validation, retries, refusals, crash recovery, PII on the wire) deterministic.

What this does NOT measure: whether Claude itself makes good decisions. That is the
job of the optional live suite (tests/live).

Usage:
    model = ScriptedModel({
        "planner": [[tool("submit_plan", ...)]],                    # 1 conversation, 1 turn
        "data":    [[tool("describe_schema")], [tool("run_sql", sql=...)], ...],
    })
    gw = model.gateway()
"""
import itertools
import json
import threading
from dataclasses import dataclass

import anthropic
import httpx2 as httpx  # the anthropic SDK 2.x transport layer

from agentops.gateway import Gateway

# Terminal tool -> agent key. The agent is identified from the tools it was offered.
TERMINAL_TO_AGENT = {
    "submit_plan": "planner",
    "submit_audience": "data",
    "submit_campaign": "campaign",
    "submit_review": "reviewer",
}

_ids = itertools.count(1)


def text(s: str) -> dict:
    return {"type": "text", "text": s}


def tool(tool_name: str, /, **input_) -> dict:
    return {"type": "tool_use", "id": f"toolu_{next(_ids):06d}", "name": tool_name, "input": input_}


@dataclass
class Fail:
    """Fail a request instead of replying.

    status: an HTTP status (429, 500, 529, ...) or "timeout" / "connection" to raise a
    transport error (the SDK maps these to APITimeoutError / APIConnectionError).
    """
    status: int | str
    times: int = 1
    agent: str | None = None   # only fail requests for this agent
    turn: int | None = None    # only fail at this turn index
    retry_after_ms: str | None = "1"


@dataclass
class Reply:
    """A turn with a non-default stop_reason / model (refusal, max_tokens, fallback)."""
    blocks: list
    stop_reason: str | None = None
    model: str | None = None
    stop_details: dict | None = None
    usage: dict | None = None   # override synthetic usage (e.g. to simulate an overrun)




class ScriptedModel:
    def __init__(self, scripts: dict[str, list], *, model: str = "claude-opus-5-5",
                 input_tokens: int | None = None, output_tokens: int = 150):
        # scripts[agent] is either a list of turns (one conversation) or, for agents that
        # run more than once (revisions), a list of conversations: [[turn, ...], [turn, ...]].
        self.scripts = {k: self._normalize(v) for k, v in scripts.items()}
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.requests: list[dict] = []
        self.failures: list[Fail] = []
        self._conversation: dict[str, int] = {}
        self._lock = threading.Lock()
        # Concurrency control: when `gate` is set (closed), successful replies block until
        # gate.set() is called; `in_flight` counts requests currently held.
        self.gate: threading.Event | None = None
        self.gate_agent: str | None = None
        self.in_flight = 0
        self.sleeps: list[float] = []  # retry delays the gateway asked to sleep

    @staticmethod
    def _normalize(v):
        # A conversation is a list of turns; a turn is a list of blocks or a Reply.
        is_multi = bool(v) and isinstance(v[0], list) and v[0] and isinstance(v[0][0], (list, Reply))
        return v if is_multi else [v]

    # -- inspection helpers ------------------------------------------------------
    def requests_for(self, agent: str) -> list[dict]:
        return [r for r in self.requests if r["_agent"] == agent]

    def wire_text(self) -> str:
        """Everything that was sent to the model, as one string."""
        return "\n".join(json.dumps({k: v for k, v in r.items() if not k.startswith("_")}) for r in self.requests)

    # -- transport -----------------------------------------------------------------
    def fail(self, status: int | str, times: int = 1, agent: str | None = None, turn: int | None = None,
             retry_after_ms: str | None = "1") -> None:
        self.failures.append(Fail(status, times, agent, turn, retry_after_ms))

    def hold(self, agent: str | None = None) -> threading.Event:
        """Hold successful replies in flight until the returned event is set
        (only replies for `agent`, if given)."""
        self.gate = threading.Event()
        self.gate_agent = agent
        return self.gate

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        tools = {t["name"] for t in body.get("tools", [])}
        agent = next((a for t, a in TERMINAL_TO_AGENT.items() if t in tools), "unknown")
        turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
        body["_agent"], body["_turn"] = agent, turn
        body["_headers"] = dict(request.headers)

        with self._lock:
            self.requests.append(body)
            for f in self.failures:
                if f.times > 0 and f.agent in (None, agent) and f.turn in (None, turn):
                    f.times -= 1
                    if f.status == "timeout":
                        raise httpx.ReadTimeout("scripted timeout", request=request)
                    if f.status == "connection":
                        raise httpx.ConnectError("scripted connection reset", request=request)
                    headers = {"request-id": "req_scripted_err"}
                    if f.retry_after_ms is not None:
                        headers["retry-after-ms"] = f.retry_after_ms
                    return httpx.Response(
                        f.status, headers=headers,
                        json={"type": "error", "error": {"type": "api_error", "message": f"scripted {f.status}"}})
            if turn == 0:
                self._conversation[agent] = self._conversation.get(agent, -1) + 1
            conv = self._conversation.get(agent, 0)

        try:
            spec = self.scripts[agent][conv][turn]
        except (KeyError, IndexError):
            # 400 is not retried by the SDK, so a broken script fails fast and legibly.
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error",
                "message": f"SCRIPT_EXHAUSTED agent={agent} conversation={conv} turn={turn}"}})

        reply = spec if isinstance(spec, Reply) else Reply(blocks=spec)
        blocks = [dict(b, id=f"toolu_{next(_ids):06d}") if b["type"] == "tool_use" else b for b in reply.blocks]
        stop = reply.stop_reason or ("tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn")
        msg = {
            "id": f"msg_scripted_{next(_ids):06d}",
            "type": "message",
            "role": "assistant",
            "model": reply.model or self.model,
            "content": blocks,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {
                # Synthetic, deterministic token counts (~4 chars/token) - NOT real usage.
                "input_tokens": self.input_tokens or max(1, len(request.content) // 4),
                "output_tokens": self.output_tokens,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
        }
        if reply.stop_details:
            msg["stop_details"] = reply.stop_details
        if reply.usage:
            msg["usage"].update(reply.usage)
        if self.gate is not None and self.gate_agent in (None, agent):
            with self._lock:
                self.in_flight += 1
            try:
                if not self.gate.wait(timeout=30):
                    raise AssertionError("scripted gate never opened")
            finally:
                with self._lock:
                    self.in_flight -= 1
        return httpx.Response(200, json=msg, headers={"request-id": f"req_scripted_{next(_ids):06d}"})

    def client(self) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key="scripted-test-key",
            http_client=httpx.Client(transport=httpx.MockTransport(self._handle)),
        )

    def gateway(self, max_attempts: int = 3) -> Gateway:
        # Retry delays are recorded, not slept, so retry tests stay fast and deterministic.
        return Gateway(client=self.client(), max_attempts=max_attempts, sleep=self.sleeps.append)
