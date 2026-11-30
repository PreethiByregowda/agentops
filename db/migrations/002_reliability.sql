-- Phase 2.2: budget reservations, per-attempt retry telemetry, execution leases.
-- Fresh databases get the same objects from db/init/01_schema.sql.

-- Budget ledger: every model attempt reserves its worst-case cost before it is sent.
CREATE TABLE IF NOT EXISTS platform.budget_reservations (
    id            BIGSERIAL PRIMARY KEY,
    run_id        UUID NOT NULL REFERENCES platform.runs(run_id),
    call_id       UUID NOT NULL,            -- one logical gateway call (spans retries)
    attempt       INT NOT NULL,
    agent         TEXT NOT NULL,
    max_tokens    INT NOT NULL,             -- output cap actually granted for this attempt
    reserved_usd  NUMERIC(12, 6) NOT NULL CHECK (reserved_usd >= 0),
    actual_usd    NUMERIC(12, 6),
    status        TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released', 'unknown')),
    overrun       BOOLEAN NOT NULL DEFAULT false,   -- actual > reserved (should never happen)
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS budget_reservations_run_status ON platform.budget_reservations (run_id, status);

-- One row per HTTP attempt. Tokens/cost live only in llm_calls (one row per billed response).
CREATE TABLE IF NOT EXISTS platform.llm_attempts (
    id               BIGSERIAL PRIMARY KEY,
    run_id           UUID REFERENCES platform.runs(run_id),
    call_id          UUID NOT NULL,
    attempt          INT NOT NULL,
    agent            TEXT NOT NULL,
    provider         TEXT NOT NULL,
    model            TEXT NOT NULL,          -- requested model (served model is in llm_calls)
    outcome          TEXT NOT NULL CHECK (outcome IN ('success', 'refusal', 'error')),
    failure_category TEXT CHECK (failure_category IN
                     ('rate_limit', 'overloaded', 'server_error', 'timeout', 'connection',
                      'client_error', 'refusal')),
    http_status      INT,
    retry_delay_ms   INT,                    -- delay before the next attempt; NULL if none
    will_retry       BOOLEAN NOT NULL DEFAULT false,
    latency_ms       INT NOT NULL,
    request_id       TEXT,
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (call_id, attempt)
);

ALTER TABLE platform.llm_calls ADD COLUMN IF NOT EXISTS call_id UUID;
ALTER TABLE platform.llm_calls ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 1;

-- Execution lease: only one worker may execute a run at a time.
ALTER TABLE platform.runs ADD COLUMN IF NOT EXISTS lease_owner TEXT;
ALTER TABLE platform.runs ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;
