# Architecture and analytical methods

The project separates side effects from read-only coaching queries:

```text
Local FIT/TCX/GPX/CSV ─┐
                      ├─ Provider/parser → Pydantic records → SQLite + original raw bytes
Official Personal API ┘                                    │
                                                  read-only service
                                                          │
                                               ten MCP tools / CLI reports
```

`config.py` loads environment settings; `models.py` validates canonical records and
athlete configuration. `providers.py` defines a common provider/request/result
boundary and the optional official adapter. `importers.py` handles local file formats.
`db.py` owns explicit write transactions, immutable raw hashes and read-only connections.
`metrics.py` is pure numerical code; `service.py` handles bounded queries and attribution.
`server.py` registers ten tools on the current MCP Python SDK v2 `MCPServer`.

There is no model-provider API key and no direct LLM invocation. An MCP client is
responsible for any subsequent AI use; the application makes no such network calls.

## Persistence

Migration `001_initial.sql` creates activities, laps, samples, daily HRV, a separate
Garmin overnight HRV series, resting HR, sleep, weight, training plans, athlete settings,
raw-source references, activity/source provenance, sync history and migration history.
`PRAGMA user_version` and `schema_migrations` track the applied version. Initialization
is transactional/idempotent; unknown newer schemas fail closed. Extend future schema
versions with explicit migration steps; never modify an existing user database ad hoc.

Writes use foreign keys, bounded lock waits and `BEGIN IMMEDIATE`; initialization uses
an exclusive migration transaction. WAL supports concurrent readers. Reads use SQLite
URI `mode=ro`, `query_only=ON` and a read transaction. No MCP request initializes or
migrates a database. An uninitialized quality-status request reports that state.

Normalized timestamps are offset-aware UTC ISO 8601. Athlete-local calendar windows
are converted to half-open UTC intervals. Raw original timezone/bytes are retained.
Day/week assignment uses activity start time; a cross-midnight activity is not split.
All SQL inputs are parameters; only internal fixed column/table names are composed.

Back up the SQLite database with SQLite's online backup facility, or stop writers
before copying the database plus relevant WAL files. Back up raw bytes alongside it.
No raw-source deletion, automatic retention policy or destructive cleanup is provided.

## Calculation rules

- **Weekly volume/frequency:** ISO Monday weeks in the configured timezone, durations
  in seconds and observed distances in metres. Partial distances retain a known-session
  count. A week with no known distance has null distance. Zero logged sessions means
  no imported sessions, not verified absence of training. Frequency is sessions × 7 / days.
- **Consistency:** fraction of calendar days with a logged activity and longest gap
  without one. Missing logs are not assumed rest days. Boundary weeks may be partial.
- **Pace:** sum of durations / sum of distances × 1000 for running, × 100 for swimming,
  using only activities with both values and positive distance. No duration from an
  activity lacking distance is allowed to distort pace. Time-weighted mean HR uses
  only activities with source mean HR. These trends do not control for terrain,
  conditions, workout structure or pool/open-water differences.
- **Zones:** the configured upper FTP ratios (default 55/75/90/105/120/150%) produce
  seven cycling zones. Running HR defaults to max-HR upper ratios 60/70/80/90%.
  Exactly-on-boundary samples belong to the lower zone. A left sample's measurement
  represents the following interval only if that interval is positive and no longer
  than the configurable maximum gap (default 30 s). Unknown samples/gaps are excluded.
  Coverage uses the observed elapsed timeline; pauses may remain when timer states
  are unavailable. Whole-activity means do not invent time in zones.
- **Load:** reported values retain their method; cycling with measured normalized power
  and configured FTP can estimate `100 × hours × (NP/FTP)^2`. Otherwise a reported
  mean HR plus configured resting/max HR can estimate `minutes × (HR-rest)/(max-rest)`.
  The latter is explicitly a proxy, not TRIMP/TSS/Garmin load. Missing inputs yield null.
  The inclusive rolling 7/28 local days retain separate totals per method and never sum
  incompatible units. No acute/chronic risk score or clinical prediction is produced.
- **Recovery trends:** recent seven calendar days versus a preceding non-overlapping
  baseline (default 28 days). Defaults require at least 14 baseline and three recent
  observed days; both are configurable. Median difference and percent change are
  derived only when sufficient observations exist; missing days are not interpolated.
  Manual RMSSD and Garmin overnight HRV never share a baseline. RHR, sleep and weight
  use the same explicit descriptive window algorithm, with their respective units.
- **Decoupling:** for a ride of at least 30 minutes, compare time-weighted power/HR in
  the first and second temporal halves. Each half needs at least 80% simultaneous
  coverage; elapsed time cannot exceed active duration by over 5%, and weighted power
  coefficient of variation must be at most 0.15. All three thresholds are documented;
  configurable duration, coverage and variability limits live in the athlete profile.
  `100 × (EF_first - EF_second) / EF_first` gives a signed percentage. Positive means
  reduced power per heartbeat later. This descriptive heuristic is not a claim of
  physiological validity across arbitrary rides, heat, hydration or terrain.

Source measurements, derived values and estimates carry distinct `kind` labels.
Device-reported measurements can themselves be imperfect estimates of physiology.
Synthetic flags propagate to responses. No fabricated thresholds, HRV baseline,
calorie model, training readiness score or race prediction fills missing data.

## Bounds and security

Activities: 100 per page. Activity samples: 1,000 per page. Laps: 100 per page.
Analysis windows: at most 366 days and 20,000 activities. Sample-intensive sport
analyses cap at 500,000 samples and reject an over-limit request rather than silently
truncate it. Date ranges and pagination are validated at both MCP and service boundaries.

No MCP response returns environment settings, API keys, token bodies, raw files,
source file paths or account IDs. Fixed application error messages prevent library
tracebacks and remote error bodies escaping. Logs are JSON on stderr with no athlete
payloads. External telemetry is absent; the MCP OpenTelemetry SDK is explicitly disabled.
The local database is not an authorization boundary between processes running as the
same OS user. HTTP remains loopback-only; remote authentication is future work.
