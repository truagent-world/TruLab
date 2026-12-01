CREATE TABLE resources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    available INTEGER NOT NULL,
    reserved INTEGER NOT NULL DEFAULT 0,
    rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE allocations (
    id TEXT PRIMARY KEY,
    req_id TEXT NOT NULL,
    resource_id TEXT NOT NULL REFERENCES resources(id),
    owner TEXT NOT NULL,
    units INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'HOLD',
    note TEXT NOT NULL DEFAULT '',
    decided_by TEXT,
    rev INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    actor TEXT NOT NULL,
    op TEXT NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);

INSERT INTO resources (id, title, available, reserved, rev) VALUES
    ('RES-A', 'Primary Compute Pool', 10, 0, 1),
    ('RES-B', 'Secondary Storage Pool', 10, 0, 1);
