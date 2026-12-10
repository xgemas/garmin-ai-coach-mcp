import hashlib
import sqlite3

import pytest

from garmin_ai_coach.db import CoachError, Database
from garmin_ai_coach.models import DailyMetric, ImportBatch


def test_migration_idempotent(db):
    db.initialize()
    with db.read() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 1


def test_read_only_connection_enforced(db):
    with db.read() as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM athlete_settings")


def test_reader_does_not_create_database(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(CoachError), Database(path).read():
        pass
    assert not path.exists()


def test_duplicate_hash_and_raw_preservation(db, ride):
    batch = ImportBatch(activities=[ride])
    first = db.ingest(batch, b"original bytes", "fit")
    second = db.ingest(batch, b"original bytes", "fit")
    assert first["activities_added"] == 1
    assert second["status"] == "duplicate"
    digest = hashlib.sha256(b"original bytes").hexdigest()
    assert (db.path.parent / "raw" / digest).read_bytes() == b"original bytes"
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM activities").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM activity_samples").fetchone()[0] == len(
            ride.samples
        )


def test_cross_format_dedup_enriches_missing_fields(db, ride):
    sparse = ride.model_copy(update={"avg_power_w": None, "samples": []})
    db.ingest(ImportBatch(activities=[sparse]), b"csv content", "csv")
    result = db.ingest(ImportBatch(activities=[ride]), b"fit content", "fit")
    assert result["activities_merged"] == 1
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM activities").fetchone()[0] == 1
        assert conn.execute("SELECT avg_power_w FROM activities").fetchone()[0] == 200
        assert conn.execute("SELECT count(*) FROM activity_sources").fetchone()[0] == 2


def test_conflicting_values_preserved(db, ride):
    db.ingest(ImportBatch(activities=[ride]), b"one", "fit")
    changed = ride.model_copy(update={"distance_m": 32000})
    result = db.ingest(ImportBatch(activities=[changed]), b"two", "csv")
    assert result["conflicting_fields_preserved"] == 1
    with db.read() as conn:
        assert conn.execute("SELECT distance_m FROM activities").fetchone()[0] == 30000


def test_synthetic_real_collision_rolls_back(db, ride):
    db.ingest(ImportBatch(activities=[ride]), b"synthetic", "test")
    with pytest.raises(CoachError, match="overlap"):
        db.ingest(
            ImportBatch(activities=[ride.model_copy(update={"synthetic": False})]), b"real", "fit"
        )
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM raw_sources").fetchone()[0] == 1


def test_daily_values_idempotent_and_missing_preserved(db):
    batch = ImportBatch(
        daily_metrics=[DailyMetric(day="2026-11-23", hrv_rmssd_ms=60, synthetic=True)]
    )
    db.ingest(batch, b"daily", "csv")
    db.ingest(batch, b"daily changed file formatting", "csv")
    rows = db.daily("2026-11-01", "2026-11-30")
    assert len(rows["hrv_rmssd_ms"]) == 1
    assert rows["sleep_duration_s"] == []


def test_raw_tampering_detected(db, ride):
    result = db.ingest(ImportBatch(activities=[ride]), b"integrity", "fit")
    (db.path.parent / "raw" / result["source_sha256"]).write_bytes(b"changed")
    with pytest.raises(CoachError, match="integrity"):
        db.ingest(ImportBatch(activities=[ride]), b"integrity", "fit")


def test_fractional_sample_timestamps_sort_chronologically(db, ride):
    from datetime import timedelta

    from garmin_ai_coach.models import Sample

    samples = [
        Sample(timestamp=ride.start_time + timedelta(seconds=seconds), power_w=200)
        for seconds in (0, 0.1, 0.2, 1)
    ]
    activity = ride.model_copy(update={"samples": samples})
    db.ingest(ImportBatch(activities=[activity]), b"fractional sample fixture", "fit")
    from garmin_ai_coach.db import activity_id

    rows, count = db.samples(activity_id(activity.sport, activity.start_time))
    assert count == 4
    assert rows[0]["timestamp"].endswith("00.000000+00:00")
    assert rows[1]["timestamp"].endswith("00.100000+00:00")


def test_synthetic_and_real_dates_cannot_mix(db):
    db.ingest(
        ImportBatch(
            daily_metrics=[DailyMetric(day="2026-11-01", resting_hr_bpm=42, synthetic=True)]
        ),
        b"synthetic source",
        "csv",
    )
    with pytest.raises(CoachError, match="separate databases"):
        db.ingest(
            ImportBatch(daily_metrics=[DailyMetric(day="2026-11-02", resting_hr_bpm=43)]),
            b"simulated real source",
            "csv",
        )
