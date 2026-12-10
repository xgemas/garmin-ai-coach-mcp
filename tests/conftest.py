"""Every fixture is synthetic and uses an isolated temporary database."""

from datetime import UTC, datetime, timedelta

import pytest

from garmin_ai_coach.config import Settings
from garmin_ai_coach.db import Database
from garmin_ai_coach.models import Activity, AthleteProfile, ImportBatch, Sample


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, data_dir=tmp_path / "coach")


@pytest.fixture
def db(settings):
    result = Database(settings.database_path)
    result.initialize()
    result.set_profile(AthleteProfile(cycling_ftp_w=295, max_hr_bpm=192, resting_hr_bpm=42))
    return result


@pytest.fixture
def ride():
    start = datetime(2026, 11, 23, 10, tzinfo=UTC)
    return Activity(
        sport="cycling",
        start_time=start,
        duration_s=3600,
        elapsed_s=3600,
        distance_m=30000,
        avg_power_w=200,
        normalized_power_w=205,
        avg_heart_rate_bpm=140,
        synthetic=True,
        samples=[
            Sample(
                timestamp=start + timedelta(seconds=n),
                power_w=200,
                heart_rate_bpm=140 if n < 1800 else 147,
            )
            for n in range(0, 3601, 10)
        ],
    )


@pytest.fixture
def populated(db, ride):
    db.ingest(ImportBatch(activities=[ride]), b"synthetic ride fixture", "test")
    return db
