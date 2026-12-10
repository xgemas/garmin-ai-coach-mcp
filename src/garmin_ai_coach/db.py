"""SQLite persistence: explicit writes, immutable source bytes, versioned schema."""

import hashlib
import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from .models import AthleteProfile, ImportBatch

DAILY_TABLES = {
    "hrv_rmssd_ms": "daily_hrv",
    "resting_hr_bpm": "resting_heart_rate",
    "hrv_garmin_overnight_ms": "garmin_overnight_hrv",
    "sleep_duration_s": "sleep",
    "weight_kg": "body_weight",
}


class CoachError(Exception):
    """Only fixed, non-sensitive messages are exposed by CLI/MCP."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def sql_timestamp(value: datetime) -> str:
    """Fixed-width UTC strings keep fractional-second timestamps sortable in SQLite."""
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def activity_id(sport: str, start_time: datetime) -> str:
    # Identity crosses formats; exporters often drop sub-second precision.
    key = f"garmin-coach:{sport}:{start_time.isoformat(timespec='seconds')}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


class Database:
    def __init__(self, path: Path):
        self.path = path.resolve()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        if not self.path.is_file():
            raise CoachError("Database not initialized. Run garmin-coach init first.")
        conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        if not self.path.is_file():
            raise CoachError("Database not initialized. Run garmin-coach init first.")
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN EXCLUSIVE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise CoachError("Database schema is newer than this application.")
            if version == 0:
                sql = files("garmin_ai_coach").joinpath("migrations/001_initial.sql").read_text()
                for statement in sql.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute("INSERT INTO schema_migrations VALUES (?, ?)", (1, now_iso()))
                conn.execute("PRAGMA user_version=1")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def set_profile(self, profile: AthleteProfile) -> None:
        with self.write() as conn:
            conn.execute(
                "INSERT INTO athlete_settings VALUES ('profile',?,?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (profile.model_dump_json(), now_iso()),
            )

    def profile(self) -> AthleteProfile:
        with self.read() as conn:
            row = conn.execute(
                "SELECT value_json FROM athlete_settings WHERE key='profile'"
            ).fetchone()
        return AthleteProfile.model_validate_json(row[0]) if row else AthleteProfile()

    def record_failure(self, provider: str, error_code: str) -> None:
        timestamp = now_iso()
        with self.write() as conn:
            conn.execute(
                "INSERT INTO sync_history(provider,started_at,completed_at,status,error_code) "
                "VALUES (?,?,?,'failed',?)",
                (provider, timestamp, timestamp, error_code),
            )

    def ingest(
        self, batch: ImportBatch, raw: bytes, source_format: str, provider: str = "manual"
    ) -> dict[str, Any]:
        started = now_iso()
        digest = hashlib.sha256(raw).hexdigest()
        added = merged = daily_added = conflicts = 0
        synthetic = any(a.synthetic for a in batch.activities) or any(
            d.synthetic for d in batch.daily_metrics
        )
        flags = {item.synthetic for item in [*batch.activities, *batch.daily_metrics]}
        if len(flags) > 1:
            raise CoachError("Synthetic and real records must use separate databases.")
        # Write once via exclusive create. Immutable digest address is never input-controlled.
        raw_dir = self.path.parent / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_path = raw_dir / digest
        try:
            with raw_path.open("xb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            if hashlib.sha256(raw_path.read_bytes()).hexdigest() != digest:
                raise CoachError("Raw source integrity check failed.") from None
        with self.write() as conn:
            existing_mode = conn.execute("SELECT synthetic FROM raw_sources LIMIT 1").fetchone()
            if existing_mode and bool(existing_mode[0]) != synthetic:
                raise CoachError(
                    "Synthetic and real records overlap in one database; use separate databases."
                )
            duplicate = conn.execute(
                "SELECT 1 FROM raw_sources WHERE sha256=?", (digest,)
            ).fetchone()
            if not duplicate:
                conn.execute(
                    "INSERT INTO raw_sources VALUES (?,?,?,?,?,?)",
                    (digest, source_format, len(raw), "raw/" + digest, started, int(synthetic)),
                )
                for activity in batch.activities:
                    ident = activity_id(activity.sport, activity.start_time)
                    existing = conn.execute(
                        "SELECT * FROM activities WHERE id=?", (ident,)
                    ).fetchone()
                    values = activity.model_dump(
                        mode="json", exclude={"samples", "laps", "external_id"}
                    )
                    values["start_time"] = sql_timestamp(activity.start_time)
                    if existing:
                        if bool(existing["synthetic"]) != activity.synthetic:
                            raise CoachError(
                                "Synthetic and real activity identities overlap; "
                                "use separate databases."
                            )
                        updates: dict[str, Any] = {}
                        for key, value in values.items():
                            if existing[key] is None and value is not None:
                                updates[key] = value
                            elif (
                                value is not None
                                and existing[key] is not None
                                and existing[key] != value
                            ):
                                conflicts += 1
                        if updates:
                            updates["updated_at"] = started
                            conn.execute(
                                "UPDATE activities SET "
                                + ",".join(f"{k}=?" for k in updates)
                                + " WHERE id=?",
                                (*updates.values(), ident),
                            )
                        merged += 1
                    else:
                        values = {
                            "id": ident,
                            **values,
                            "created_at": started,
                            "updated_at": started,
                        }
                        conn.execute(
                            "INSERT INTO activities ("
                            + ",".join(values)
                            + ") VALUES ("
                            + ",".join("?" for _ in values)
                            + ")",
                            tuple(values.values()),
                        )
                        added += 1
                    conn.execute(
                        "INSERT OR IGNORE INTO activity_sources VALUES (?,?,?)",
                        (ident, digest, activity.external_id),
                    )
                    for sample in activity.samples:
                        vals = sample.model_dump(mode="json")
                        vals["timestamp"] = sql_timestamp(sample.timestamp)
                        keys = list(vals)
                        merge = ",".join(
                            f"{k}=coalesce(activity_samples.{k},excluded.{k})"
                            for k in keys
                            if k != "timestamp"
                        )
                        conn.execute(
                            "INSERT INTO activity_samples (activity_id,"
                            + ",".join(keys)
                            + ") VALUES ("
                            + ",".join("?" for _ in range(len(keys) + 1))
                            + ") ON CONFLICT(activity_id,timestamp) DO UPDATE SET "
                            + merge,
                            (ident, *vals.values()),
                        )
                    for lap in activity.laps:
                        vals = lap.model_dump(mode="json")
                        vals["start_time"] = sql_timestamp(lap.start_time)
                        vals["lap_index"] = vals.pop("index")
                        conn.execute(
                            "INSERT OR IGNORE INTO activity_laps (activity_id,"
                            + ",".join(vals)
                            + ") VALUES ("
                            + ",".join("?" for _ in range(len(vals) + 1))
                            + ")",
                            (ident, *vals.values()),
                        )
                for daily in batch.daily_metrics:
                    for field, table in DAILY_TABLES.items():
                        value = getattr(daily, field)
                        if value is None:
                            continue
                        previous = conn.execute(
                            f"SELECT * FROM {table} WHERE day=?", (daily.day.isoformat(),)
                        ).fetchone()
                        if previous:
                            if bool(previous["synthetic"]) != daily.synthetic:
                                raise CoachError(
                                    "Synthetic and real recovery dates overlap; "
                                    "use separate databases."
                                )
                            conflicts += previous["value"] != value
                        else:
                            conn.execute(
                                f"INSERT INTO {table} VALUES (?,?,?,?,?)",
                                (
                                    daily.day.isoformat(),
                                    value,
                                    digest,
                                    int(daily.synthetic),
                                    started,
                                ),
                            )
                            daily_added += 1
            status = "duplicate" if duplicate else "completed"
            conn.execute(
                "INSERT INTO sync_history(provider,source_sha256,started_at,completed_at,status,"
                "activities_added,activities_merged,daily_values_added,warning_count) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    provider,
                    digest,
                    started,
                    now_iso(),
                    status,
                    added,
                    merged,
                    daily_added,
                    len(batch.warnings) + conflicts,
                ),
            )
        return {
            "status": status,
            "source_sha256": digest,
            "activities_added": added,
            "activities_merged": merged,
            "daily_values_added": daily_added,
            "conflicting_fields_preserved": conflicts,
            "warnings": batch.warnings,
            "synthetic": synthetic,
        }

    def activities(
        self, start: str, end: str, *, limit: int = 100, offset: int = 0, sport: str | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        clause = "start_time>=? AND start_time<?"
        args: list[Any] = [start, end]
        if sport:
            clause += " AND sport=?"
            args.append(sport)
        with self.read() as conn:
            total = conn.execute(
                "SELECT count(*) FROM activities WHERE " + clause, args
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM activities WHERE "
                + clause
                + " ORDER BY start_time DESC,id LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows], total

    def samples(self, ident: str, *, limit: int = 1000, offset: int = 0) -> tuple[list[dict], int]:
        with self.read() as conn:
            count = conn.execute(
                "SELECT count(*) FROM activity_samples WHERE activity_id=?", (ident,)
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT timestamp,heart_rate_bpm,power_w,speed_m_s,distance_m,"
                "cadence_rpm FROM activity_samples WHERE activity_id=? "
                "ORDER BY timestamp LIMIT ? OFFSET ?",
                (ident, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows], count

    def daily(self, start: str, end: str) -> dict[str, list[dict]]:
        with self.read() as conn:
            return {
                field: [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT day,value,synthetic FROM {table} "
                        "WHERE day>=? AND day<=? ORDER BY day",
                        (start, end),
                    )
                ]
                for field, table in DAILY_TABLES.items()
            }
