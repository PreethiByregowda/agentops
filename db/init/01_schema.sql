-- AgentOps schema.
-- Two schemas in one Postgres:
--   warehouse  : stands in for a customer's data warehouse (what agents query)
--   platform   : the agent platform's own state (runs, traces, costs, approvals, syncs)

CREATE SCHEMA IF NOT EXISTS warehouse;
CREATE SCHEMA IF NOT EXISTS platform;

-- ---------------------------------------------------------------------------
-- warehouse: synthetic e-commerce data
-- ---------------------------------------------------------------------------
CREATE TABLE warehouse.customers (
    customer_id     BIGINT PRIMARY KEY,
    email           TEXT NOT NULL,
    phone           TEXT,
    first_name      TEXT NOT NULL,
    country         TEXT NOT NULL,
    plan_tier       TEXT NOT NULL CHECK (plan_tier IN ('free', 'plus', 'pro')),
    signup_date     DATE NOT NULL,
    marketing_opt_in BOOLEAN NOT NULL
);

CREATE TABLE warehouse.orders (
    order_id     BIGINT PRIMARY KEY,
    customer_id  BIGINT NOT NULL REFERENCES warehouse.customers(customer_id),
    order_date   DATE NOT NULL,
    amount_usd   NUMERIC(10, 2) NOT NULL,
    category     TEXT NOT NULL
);

CREATE TABLE warehouse.email_events (
    event_id     BIGINT PRIMARY KEY,
    customer_id  BIGINT NOT NULL REFERENCES warehouse.customers(customer_id),
    event_type   TEXT NOT NULL CHECK (event_type IN ('sent', 'open', 'click', 'unsubscribe')),
    event_ts     TIMESTAMPTZ NOT NULL
);

CREATE INDEX ON warehouse.orders (customer_id, order_date);
CREATE INDEX ON warehouse.email_events (customer_id, event_ts);

COMMENT ON TABLE warehouse.customers IS 'One row per customer. email/phone are PII.';
COMMENT ON TABLE warehouse.orders IS 'One row per completed order.';
COMMENT ON TABLE warehouse.email_events IS 'Marketing email engagement events.';

-- ---------------------------------------------------------------------------
-- platform: agent runtime state
-- ---------------------------------------------------------------------------
CREATE TABLE platform.runs (
    run_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    TEXT NOT NULL DEFAULT 'demo',
    goal         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'awaiting_approval', 'approved',
                                   'rejected', 'activated', 'failed', 'blocked')),
    stage        TEXT,                       -- last completed stage
    state        JSONB NOT NULL DEFAULT '{}', -- stage outputs; enables resume
    error        TEXT,
    budget_usd   NUMERIC(10, 4) NOT NULL DEFAULT 1.00,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every LLM call made through the gateway (cost attribution + latency SLOs)
CREATE TABLE platform.llm_calls (
    id             BIGSERIAL PRIMARY KEY,
    run_id         UUID REFERENCES platform.runs(run_id),
    agent          TEXT NOT NULL,
    model          TEXT NOT NULL,
    input_tokens   INT NOT NULL,
    output_tokens  INT NOT NULL,
    cache_read_tokens INT NOT NULL DEFAULT 0,
    cost_usd       NUMERIC(10, 6) NOT NULL,
    latency_ms     INT NOT NULL,
    stop_reason    TEXT,
    request_id     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every tool invocation (the agent's "actions"), including guardrail denials
CREATE TABLE platform.tool_calls (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID REFERENCES platform.runs(run_id),
    agent       TEXT NOT NULL,
    tool        TEXT NOT NULL,
    input       JSONB NOT NULL,
    output      TEXT,
    is_error    BOOLEAN NOT NULL DEFAULT false,
    denied_by   TEXT,      -- guardrail/policy that blocked it, if any
    latency_ms  INT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Per-agent conversation checkpoints (append-only transcript per turn)
CREATE TABLE platform.agent_checkpoints (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID REFERENCES platform.runs(run_id),
    agent       TEXT NOT NULL,
    turn        INT NOT NULL,
    messages    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, agent, turn)
);

CREATE TABLE platform.approvals (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID REFERENCES platform.runs(run_id),
    decision    TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    decided_by  TEXT NOT NULL,
    note        TEXT,
    content_hash TEXT,   -- sha256 of the approved audience SQL + campaign
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Reverse-ETL style audience syncs: current membership per (audience, destination)
CREATE TABLE platform.audience_members (
    audience_name  TEXT NOT NULL,
    destination    TEXT NOT NULL,
    customer_id    BIGINT NOT NULL,
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (audience_name, destination, customer_id)
);

CREATE TABLE platform.syncs (
    id            BIGSERIAL PRIMARY KEY,
    run_id        UUID REFERENCES platform.runs(run_id),
    audience_name TEXT NOT NULL,
    destination   TEXT NOT NULL,
    added         INT NOT NULL,
    removed       INT NOT NULL,
    unchanged     INT NOT NULL,
    status        TEXT NOT NULL,
    detail        TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Least-privilege role used for ALL agent-generated SQL.
-- Agents can only SELECT from the warehouse; they cannot see platform tables
-- or write anything, no matter what SQL the model produces.
-- ---------------------------------------------------------------------------
-- Roles are cluster-wide, so this block is safe to re-run for additional databases
-- (e.g. the isolated `agentops_test` database the eval suite builds).
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_readonly') THEN
        CREATE ROLE agent_readonly LOGIN PASSWORD 'agent_readonly';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO agent_readonly', current_database());
END $$;
GRANT USAGE ON SCHEMA warehouse TO agent_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA warehouse TO agent_readonly;
REVOKE ALL ON SCHEMA platform FROM agent_readonly;
ALTER ROLE agent_readonly SET statement_timeout = '5s';
ALTER ROLE agent_readonly SET default_transaction_read_only = on;
