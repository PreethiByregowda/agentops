"""Persist the orchestrator's emit() stream and API actions to platform.run_events.

Isolation guarantees (so persistence cannot change orchestrator semantics):
  - writes use a dedicated per-thread connection, never the orchestrator's connection, so an
    event insert can't join, block or abort an orchestrator transaction;
  - failures are logged and swallowed; emit() never raises into the orchestrator.
"""
import logging
import threading

import psycopg

from .. import config

log = logging.getLogger("agentops.api.events")
MAX_MESSAGE_CHARS = 4000
_local = threading.local()


def _conn() -> psycopg.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None or conn.closed:
        conn = psycopg.connect(config.DATABASE_URL, autocommit=True)
        _local.conn = conn
    return conn


def close() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


def record(run_id, source: str, agent: str, kind: str, message: str) -> None:
    try:
        _conn().execute(
            "INSERT INTO platform.run_events (run_id, source, agent, kind, message) VALUES (%s,%s,%s,%s,%s)",
            (run_id, source, agent[:64], kind[:32], str(message)[:MAX_MESSAGE_CHARS]))
    except Exception:  # never let persistence break execution
        log.exception("failed to persist run event for %s", run_id)
        close()


def emitter(run_id):
    """An emit(agent, kind, message) callback for orchestrator.execute()/activate()."""
    return lambda agent, kind, message: record(run_id, "orchestrator", agent, kind, message)
