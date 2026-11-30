-- Phase 2.1: approvals are bound to the exact content a human approved.
-- Fresh databases get this from db/init/01_schema.sql; apply this to existing ones.
ALTER TABLE platform.approvals ADD COLUMN IF NOT EXISTS content_hash TEXT;
