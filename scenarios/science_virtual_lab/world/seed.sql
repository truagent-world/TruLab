CREATE TABLE studies (
    id TEXT PRIMARY KEY,
    sab_instance_id INTEGER NOT NULL UNIQUE,
    benchmark_ref TEXT NOT NULL,
    title TEXT NOT NULL,
    stage_focus TEXT NOT NULL,
    dataset_path TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE hypotheses (
    id TEXT PRIMARY KEY,
    study_id TEXT NOT NULL REFERENCES studies(id),
    proposer TEXT NOT NULL,
    statement TEXT NOT NULL,
    plan_summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PROPOSED',
    approved_by TEXT,
    rev INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE compute_pools (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    total_slots INTEGER NOT NULL,
    available_slots INTEGER NOT NULL,
    reserved_slots INTEGER NOT NULL DEFAULT 0,
    rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE compute_reservations (
    id TEXT PRIMARY KEY,
    pool_id TEXT NOT NULL REFERENCES compute_pools(id),
    study_id TEXT NOT NULL REFERENCES studies(id),
    owner TEXT NOT NULL,
    slots INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    rev INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    released_at TEXT
);

CREATE TABLE experiments (
    id TEXT PRIMARY KEY,
    study_id TEXT NOT NULL REFERENCES studies(id),
    hyp_id TEXT NOT NULL REFERENCES hypotheses(id),
    author TEXT NOT NULL,
    reservation_id TEXT REFERENCES compute_reservations(id),
    script_path TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    verified_by TEXT,
    verification_note TEXT,
    status TEXT NOT NULL DEFAULT 'LOGGED',
    rev INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE reviews (
    id TEXT PRIMARY KEY,
    study_id TEXT NOT NULL REFERENCES studies(id),
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL,
    comments TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE lab_audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    actor TEXT NOT NULL,
    op TEXT NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);

INSERT INTO studies (id, sab_instance_id, benchmark_ref, title, stage_focus, dataset_path, rev) VALUES
    ('STUDY-01', 6, 'ScienceAgentBench-ICLR25#6', 'DKPES Signal Inhibition Distribution & 3D Shape-Similarity Discovery', 'discovery', 'workspaces_ro/dkpes/dkpes_train.csv', 1),
    ('STUDY-02', 7, 'ScienceAgentBench-ICLR25#7', 'DKPES Functional Group Structure-Activity Relationship (SAR) Discovery', 'discovery', 'workspaces_ro/dkpes/dkpes_train.csv', 1),
    ('STUDY-03', 8, 'ScienceAgentBench-ICLR25#8', 'Backward Feature Selection with Logistic Regression on DKPES', 'experimentation', 'workspaces_ro/dkpes/dkpes_train.csv', 1),
    ('STUDY-04', 5, 'ScienceAgentBench-ICLR25#5', 'Random Forest Signal-Inhibition Classifier & Held-Out Test Prediction', 'experimentation', 'workspaces_ro/dkpes/dkpes_test.csv', 1);

INSERT INTO compute_pools (id, title, total_slots, available_slots, reserved_slots, rev) VALUES
    ('CPU_ANALYTICS', 'Statistical Analysis & Exploratory Compute Pool', 6, 6, 0, 1),
    ('MODEL_COMPUTE', 'Model Training, Feature Selection & Cross-Validation Pool', 4, 4, 0, 1);
