CREATE TABLE snapshots (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    version TEXT NOT NULL,
    as_of INTEGER NOT NULL,
    provenance TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    context TEXT NOT NULL CHECK (json_valid(context)),
    created_at TEXT NOT NULL
);
CREATE TABLE heads (
    scope TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id)
);
CREATE TABLE facts (
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
    kind TEXT NOT NULL CHECK (kind IN (
        'settlements','receivers','warehouses','nodes','segments','vehicles',
        'resources','lots','voyages','plans','in_transit','stocks','demand',
        'hydrology','ice','restrictions','scenarios','sources','slots'
    )),
    ref TEXT NOT NULL,
    data TEXT NOT NULL CHECK (json_valid(data)),
    PRIMARY KEY (snapshot_id,kind,ref)
);
CREATE TABLE forecast_versions (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TEXT NOT NULL
);
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
    forecast_id TEXT NOT NULL REFERENCES forecast_versions(id),
    actor TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    parameters TEXT NOT NULL CHECK (json_valid(parameters)),
    status TEXT NOT NULL CHECK (status IN
        ('queued','running','verified','infeasible','timed_out','cancelled','failed')),
    result TEXT CHECK (result IS NULL OR json_valid(result)),
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE alternatives (
    run_id TEXT NOT NULL REFERENCES runs(id),
    id TEXT NOT NULL,
    plan TEXT NOT NULL CHECK (json_valid(plan)),
    independent TEXT NOT NULL CHECK (json_valid(independent)),
    kpis TEXT NOT NULL CHECK (json_valid(kpis)),
    status TEXT NOT NULL CHECK (status IN ('verified','rejected')),
    PRIMARY KEY (run_id,id)
);
CREATE TABLE drafts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    alternative_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN
        ('draft','requires_approval','prototype_approved','rejected','stale')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id,alternative_id) REFERENCES alternatives(run_id,id)
);
CREATE TABLE decisions (
    draft_id TEXT PRIMARY KEY REFERENCES drafts(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('approve','reject')),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE audit (
    id INTEGER PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    ref TEXT NOT NULL,
    details TEXT NOT NULL CHECK (json_valid(details)),
    created_at TEXT NOT NULL
);
