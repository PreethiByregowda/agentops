"""Postgres access. Two connections, two trust levels:

- platform(): the platform's own role - reads/writes run state, traces, costs.
- agent():    the least-privilege `agent_readonly` role - the ONLY connection that
              ever executes model-generated SQL. Read-only, warehouse-only, 5s timeout.

Connections are per-thread so concurrent workflows never share a session/transaction.
"""
import json
import threading

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import config

_local = threading.local()


def _conn(attr: str, url: str) -> psycopg.Connection:
    conn = getattr(_local, attr, None)
    if conn is None or conn.closed or conn.broken:
        conn = psycopg.connect(url, autocommit=True, row_factory=dict_row)
        setattr(_local, attr, conn)
    return conn


def platform() -> psycopg.Connection:
    return _conn("platform", config.DATABASE_URL)


def agent() -> psycopg.Connection:
    return _conn("agent", config.AGENT_DATABASE_URL)


def close() -> None:
    for attr in ("platform", "agent"):
        conn = getattr(_local, attr, None)
        if conn is not None:
            conn.close()
            setattr(_local, attr, None)


def q(sql: str, params=None) -> list[dict]:
    with platform().cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def q1(sql: str, params=None) -> dict | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=str))
