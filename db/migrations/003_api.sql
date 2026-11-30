-- F0: HTTP API support. Additive only; the orchestrator and CLI are unaffected.
--
-- runs.execution_mode: 'live' | 'simulated', set once by the API when it creates a run.
--   NULL = created outside the API (CLI, tests) and reported as "unknown", never as live.
-- runs.created_by: authenticated identity that created the run via the API.
-- run_events: narrative events (the orchestrator's emit() stream + API actions), which were
--   previously printed by the CLI and lost.
--
-- Rollback:
--   DROP TRIGGER IF EXISTS runs_execution_mode_immutable ON platform.runs;
--   DROP FUNCTION IF EXISTS platform.forbid_execution_mode_change();
--   DROP TABLE IF EXISTS platform.run_events;
--   ALTER TABLE platform.runs DROP COLUMN IF EXISTS execution_mode, DROP COLUMN IF EXISTS created_by;

ALTER TABLE platform.runs ADD COLUMN IF NOT EXISTS execution_mode TEXT
    CHECK (execution_mode IN ('live', 'simulated'));
ALTER TABLE platform.runs ADD COLUMN IF NOT EXISTS created_by TEXT;

-- A run's mode can be set once (NULL -> value) and never changed afterwards.
CREATE OR REPLACE FUNCTION platform.forbid_execution_mode_change() RETURNS trigger AS $$
BEGIN
    IF OLD.execution_mode IS NOT NULL AND NEW.execution_mode IS DISTINCT FROM OLD.execution_mode THEN
        RAISE EXCEPTION 'execution_mode of run % is immutable (%)', OLD.run_id, OLD.execution_mode;
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS runs_execution_mode_immutable ON platform.runs;
CREATE TRIGGER runs_execution_mode_immutable
    BEFORE UPDATE OF execution_mode ON platform.runs
    FOR EACH ROW EXECUTE FUNCTION platform.forbid_execution_mode_change();

CREATE TABLE IF NOT EXISTS platform.run_events (
    id          BIGSERIAL PRIMARY KEY,
    run_id      UUID NOT NULL REFERENCES platform.runs(run_id),
    source      TEXT NOT NULL CHECK (source IN ('orchestrator', 'api')),
    agent       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    message     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS run_events_run_id ON platform.run_events (run_id, id);
CREATE INDEX IF NOT EXISTS runs_live_created ON platform.runs (created_at) WHERE execution_mode = 'live';
