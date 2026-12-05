CREATE TRIGGER immutable_snapshot_delete BEFORE DELETE ON snapshots
BEGIN SELECT RAISE(ABORT,'immutable snapshot'); END;
CREATE TRIGGER immutable_forecast_delete BEFORE DELETE ON forecast_versions
BEGIN SELECT RAISE(ABORT,'immutable forecast'); END;
CREATE TRIGGER immutable_fact_delete BEFORE DELETE ON facts
BEGIN SELECT RAISE(ABORT,'immutable fact'); END;
CREATE TRIGGER immutable_alternative_delete BEFORE DELETE ON alternatives
BEGIN SELECT RAISE(ABORT,'immutable alternative'); END;
CREATE TRIGGER immutable_run_delete BEFORE DELETE ON runs
BEGIN SELECT RAISE(ABORT,'immutable run'); END;
CREATE TRIGGER immutable_decision_update BEFORE UPDATE ON decisions
BEGIN SELECT RAISE(ABORT,'immutable decision'); END;
CREATE TRIGGER immutable_decision_delete BEFORE DELETE ON decisions
BEGIN SELECT RAISE(ABORT,'immutable decision'); END;
