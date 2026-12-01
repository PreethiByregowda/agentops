-- F3: durable audit for human decisions and activation. Additive only.
--
-- syncs.activated_by        : authenticated principal that activated (NULL for CLI / pre-F3 syncs)
-- activation_attempts       : every activation attempt (succeeded / refused / failed), written by the
--                             orchestrator itself, so it is durable and covers the CLI too
-- append-only triggers      : approvals, syncs and activation_attempts can't be UPDATEd or DELETEd
--                             (TRUNCATE, used only by the test harness, is unaffected)
--
-- Rollback:
--   DROP TRIGGER IF EXISTS approvals_append_only ON platform.approvals;
--   DROP TRIGGER IF EXISTS syncs_append_only ON platform.syncs;
--   DROP TRIGGER IF EXISTS activation_attempts_append_only ON platform.activation_attempts;
--   DROP FUNCTION IF EXISTS platform.forbid_audit_change();
--   DROP TABLE IF EXISTS platform.activation_attempts;
--   ALTER TABLE platform.syncs DROP COLUMN IF EXISTS activated_by;

ALTER TABLE platform.syncs ADD COLUMN IF NOT EXISTS activated_by TEXT;

CREATE TABLE IF NOT EXISTS platform.activation_attempts (
    id            BIGSERIAL PRIMARY KEY,
    run_id        UUID NOT NULL REFERENCES platform.runs(run_id),
    attempted_by  TEXT,                       -- principal; NULL when activated outside the API (CLI)
    outcome       TEXT NOT NULL CHECK (outcome IN ('succeeded', 'refused', 'failed')),
    reason        TEXT,                       -- refusal reason, or the failure's error class (never raw error text)
    sync_id       BIGINT REFERENCES platform.syncs(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS activation_attempts_run ON platform.activation_attempts (run_id, id);

CREATE OR REPLACE FUNCTION platform.forbid_audit_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only (audit record)', TG_TABLE_NAME;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS approvals_append_only ON platform.approvals;
CREATE TRIGGER approvals_append_only BEFORE UPDATE OR DELETE ON platform.approvals
    FOR EACH ROW EXECUTE FUNCTION platform.forbid_audit_change();
DROP TRIGGER IF EXISTS syncs_append_only ON platform.syncs;
CREATE TRIGGER syncs_append_only BEFORE UPDATE OR DELETE ON platform.syncs
    FOR EACH ROW EXECUTE FUNCTION platform.forbid_audit_change();
DROP TRIGGER IF EXISTS activation_attempts_append_only ON platform.activation_attempts;
CREATE TRIGGER activation_attempts_append_only BEFORE UPDATE OR DELETE ON platform.activation_attempts
    FOR EACH ROW EXECUTE FUNCTION platform.forbid_audit_change();
