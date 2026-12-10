# Manual import contracts

All input is local and read-only at its source. Supported extensions are `.fit`,
`.tcx`, `.gpx` and `.csv`, case-insensitive. The default file limit is 50 MiB and
the default record/sample limit is 200,000 per file. Limits are configurable.
Sources are validated completely before normalized rows are committed.

## Canonical activity CSV (UTF-8, comma-delimited)

Required headers: `sport,start_time,duration_s`.

Optional headers: `external_id,elapsed_s,distance_m,avg_heart_rate_bpm,avg_power_w,normalized_power_w,training_load,training_load_method,synthetic`.

```csv
sport,start_time,duration_s,distance_m,avg_heart_rate_bpm,synthetic
running,2026-11-23T10:00:00Z,2400,8000,145,true
swimming,2026-11-23T12:00:00+01:00,2700,1800,,true
```

`sport` accepts swimming/cycling/running aliases; unsupported types become `other`.
Duration is seconds, or `HH:MM:SS` / `MM:SS`. Distance is metres; HR is bpm and power
is watts. Empty cells or `--` are missing, not zero. A genuine zero power or zero
distance remains zero. NaN, infinity and physically invalid negative measurements
are rejected. A supplied training-load value **requires** its explicit method name;
arbitrary load methods are kept separate in analytical output.

UTC/offset-qualified ISO 8601 timestamps are preferred. Unqualified local timestamps
require `--timezone Europe/Copenhagen` (or another IANA timezone). Ambiguous autumn
DST times and nonexistent spring DST times are rejected; add an explicit UTC offset.

## English Garmin activities CSV

Recognized required headers: `Activity Type,Date,Time`. Optional recognized headers:
`Activity ID,Distance,Avg HR,Avg Power`. Other columns are retained only in the raw
file. Garmin's generic `Distance` heading does not establish units: explicitly pass
`--distance-unit m`, `km` or `mi`. This applies to the whole file; a mixed-unit export
must first be normalized into canonical CSV. The app does not guess language,
decimal separators, unit systems, exercise names or date locale.

## Daily/recovery CSV

Required header: `day` in `YYYY-MM-DD` format, plus at least one measurement per row.
Optional measurement headers: `hrv_rmssd_ms,resting_hr_bpm,sleep_duration_s,weight_kg`.
Optional `synthetic` accepts true/false or 1/0. The day is the athlete-local day; for
sleep it is the associated waking day's date, not an inferred UTC day.

```csv
day,hrv_rmssd_ms,resting_hr_bpm,sleep_duration_s,weight_kg,synthetic
2026-11-23,60,42,28000,88,true
2026-11-24,,43,27000,,true
```

HRV is RMSSD in milliseconds. Do not put SDNN or a readiness score in this column.
The official provider has its own Garmin overnight HRV series with a separate baseline.

## FIT

Uses the [official Garmin Python FIT SDK](https://github.com/garmin/fit-python-sdk).
CRC failures and decoder errors reject the complete file. Activity sessions, laps,
timestamps, distance, power, HR, speed and cadence are normalized where available.
All sessions in a multisport file are imported separately. Monitoring-only FIT
and course/workout files without completed activity sessions are rejected. Device
fields not normalized remain available in the locally retained original bytes.

## TCX

Parses namespace-independent activity/lap/trackpoint fields. Lap durations are required;
activity duration is their sum. Lap distances are summed only when every lap has a
distance. Samples include timestamps, HR, distance, cadence and extension speed/power
when present. Duplicate contradictory samples are rejected. XML entities are disabled.

## GPX

Requires tracks with at least two uniquely increasing timed points. Untimed routes
are rejected. Use `--sport` when a track has no recognized type. Elapsed duration is
derived from timestamps and includes pauses; no moving duration is invented.
Distance is a labelled 2D great-circle **estimate** that excludes gaps between track
segments. Partial coordinates do not produce a total distance. Coordinates remain
only in original raw bytes and are excluded from normalized MCP samples.

## Identity and corrections

Original content is SHA-256-addressed. Activity identity combines UTC start time
(whole-second precision) and normalized sport, so exports of the same activity in
different formats enrich one record. This deliberately trades sensitivity to sub-second
export differences for a rare collision risk when two same-sport activities start in
the same second. Conflicting known summary values are kept and flagged. Missing
fields can be enriched; samples are keyed by timestamp and laps by index.

Importing identical bytes again records a duplicate sync outcome without inserting
another activity. Daily measurements are keyed by day and metric series. A repeated
non-null conflicting daily value does not silently replace an existing value.
Raw bytes can remain orphaned after a failed normalized transaction; they never count
as successfully imported records and may be inspected locally during reconciliation.

FIT sensor quality: heart-rate values outside the canonical 20?260 bpm range,
including zero-valued sensor dropouts, are normalized to missing values. Counts
are reported as import warnings; the original bytes are preserved. These gaps
are excluded from time-in-zone and decoupling calculations, never interpolated.

The FIT protocol permits a zero optional checksum in a 14-byte header. That case
is accepted only with an exact file length, valid FIT signature and a valid mandatory
full-file CRC. Nonzero invalid header checksums and invalid full-file CRCs are rejected.
Reference: https://developer.garmin.com/fit/protocol/
