CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE raw_sources (
    sha256 TEXT PRIMARY KEY, format TEXT NOT NULL, byte_count INTEGER NOT NULL,
    stored_at TEXT NOT NULL, imported_at TEXT NOT NULL, synthetic INTEGER NOT NULL
);
CREATE TABLE activities (
    id TEXT PRIMARY KEY, sport TEXT NOT NULL, start_time TEXT NOT NULL,
    original_timezone TEXT NOT NULL, duration_s REAL NOT NULL, duration_kind TEXT NOT NULL,
    elapsed_s REAL, distance_m REAL, distance_kind TEXT NOT NULL,
    avg_heart_rate_bpm REAL, avg_power_w REAL, normalized_power_w REAL,
    training_load REAL, training_load_method TEXT, synthetic INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX activities_start ON activities(start_time, id);
CREATE TABLE activity_sources (
    activity_id TEXT NOT NULL REFERENCES activities(id),
    source_sha256 TEXT NOT NULL REFERENCES raw_sources(sha256),
    external_id TEXT, PRIMARY KEY(activity_id, source_sha256)
);
CREATE TABLE activity_laps (
    activity_id TEXT NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    lap_index INTEGER NOT NULL, start_time TEXT NOT NULL, duration_s REAL NOT NULL,
    distance_m REAL, avg_heart_rate_bpm REAL, avg_power_w REAL,
    PRIMARY KEY(activity_id, lap_index)
);
CREATE TABLE activity_samples (
    activity_id TEXT NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    timestamp TEXT NOT NULL, heart_rate_bpm REAL, power_w REAL, speed_m_s REAL,
    distance_m REAL, cadence_rpm REAL, PRIMARY KEY(activity_id, timestamp)
);
CREATE TABLE daily_hrv (
    day TEXT PRIMARY KEY, value REAL NOT NULL, source_sha256 TEXT NOT NULL
    REFERENCES raw_sources(sha256), synthetic INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE resting_heart_rate (
    day TEXT PRIMARY KEY, value REAL NOT NULL, source_sha256 TEXT NOT NULL
    REFERENCES raw_sources(sha256), synthetic INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE garmin_overnight_hrv (
    day TEXT PRIMARY KEY, value REAL NOT NULL, source_sha256 TEXT NOT NULL
    REFERENCES raw_sources(sha256), synthetic INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE sleep (
    day TEXT PRIMARY KEY, value REAL NOT NULL, source_sha256 TEXT NOT NULL
    REFERENCES raw_sources(sha256), synthetic INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE body_weight (
    day TEXT PRIMARY KEY, value REAL NOT NULL, source_sha256 TEXT NOT NULL
    REFERENCES raw_sources(sha256), synthetic INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE training_plans (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, starts_on TEXT, ends_on TEXT,
    payload_json TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE athlete_settings (
    key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE sync_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL,
    source_sha256 TEXT, started_at TEXT NOT NULL, completed_at TEXT NOT NULL,
    status TEXT NOT NULL, activities_added INTEGER NOT NULL DEFAULT 0,
    activities_merged INTEGER NOT NULL DEFAULT 0, daily_values_added INTEGER NOT NULL DEFAULT 0,
    warning_count INTEGER NOT NULL DEFAULT 0, error_code TEXT
);
