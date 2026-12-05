CREATE INDEX runs_status ON runs(status);
CREATE INDEX runs_snapshot ON runs(snapshot_id, created_at);
CREATE INDEX drafts_run ON drafts(run_id);
CREATE TRIGGER immutable_snapshot BEFORE UPDATE ON snapshots
BEGIN SELECT RAISE(ABORT,'immutable snapshot'); END;
CREATE TRIGGER immutable_forecast BEFORE UPDATE ON forecast_versions
BEGIN SELECT RAISE(ABORT,'immutable forecast'); END;
CREATE TRIGGER immutable_fact BEFORE UPDATE ON facts
BEGIN SELECT RAISE(ABORT,'immutable fact'); END;
CREATE TRIGGER immutable_alternative BEFORE UPDATE ON alternatives
BEGIN SELECT RAISE(ABORT,'immutable alternative'); END;
CREATE TRIGGER immutable_audit_before_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT,'immutable audit'); END;
CREATE TRIGGER immutable_audit_before_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT,'immutable audit'); END;
CREATE TRIGGER terminal_runs BEFORE UPDATE ON runs
WHEN OLD.status NOT IN ('queued','running')
BEGIN SELECT RAISE(ABORT,'immutable result'); END;
