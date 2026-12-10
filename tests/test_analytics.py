from datetime import UTC, date, datetime, timedelta

import pytest

from garmin_ai_coach.metrics import decoupling, load_for_activity, recovery_trend, zones
from garmin_ai_coach.models import Activity, AthleteProfile, DailyMetric, ImportBatch
from garmin_ai_coach.service import CoachService


def test_decoupling_time_weighted_halves(ride):
    result = decoupling(
        ride.model_dump(mode="json"),
        [r.model_dump(mode="json") for r in ride.samples],
        AthleteProfile(),
    )
    assert result["value"] == pytest.approx(100 * (1 - 140 / 147), abs=0.001)
    assert result["half_coverage_fractions"] == [1, 1]


def test_decoupling_refuses_sparse_data(ride):
    result = decoupling(
        ride.model_dump(mode="json"),
        [r.model_dump(mode="json") for r in ride.samples[::20]],
        AthleteProfile(),
    )
    assert result["value"] is None
    assert "coverage" in result["reason"]


def test_decoupling_refuses_intervals(ride):
    samples = [r.model_dump(mode="json") for r in ride.samples]
    for i, row in enumerate(samples):
        row["power_w"] = 100 if i % 2 else 400
    assert decoupling(ride.model_dump(mode="json"), samples, AthleteProfile())["value"] is None


def test_zones_use_time_and_keep_unknown_gaps():
    start = datetime(2026, 11, 23, tzinfo=UTC)
    samples = [
        {"timestamp": (start + timedelta(seconds=s)).isoformat(), "power_w": p}
        for s, p in [(0, 100), (10, 200), (30, None), (40, 100), (100, 100)]
    ]
    result = zones(samples, "power_w", [150], 100, 30)
    assert result["zones"] == [{"zone": 1, "seconds": 10}, {"zone": 2, "seconds": 20}]
    assert result["coverage_fraction"] == 0.3


def test_cycling_load_uses_np_not_average_power(ride):
    result = load_for_activity(ride.model_dump(mode="json"), AthleteProfile(cycling_ftp_w=295))
    assert result["value"] == pytest.approx(100 * (205 / 295) ** 2, abs=0.001)
    assert result["kind"] == "estimate"


def test_missing_load_is_not_zero(ride):
    activity = ride.model_dump(mode="json")
    activity["normalized_power_w"] = None
    activity["avg_heart_rate_bpm"] = None
    assert load_for_activity(activity, AthleteProfile())["value"] is None


def test_recovery_nonoverlapping_baseline():
    end = date(2026, 11, 28)
    rows = [{"day": str(end - timedelta(days=i)), "value": 50 if i >= 7 else 60} for i in range(35)]
    result = recovery_trend(rows, end)
    assert result["baseline_observed_days"] == 28
    assert result["recent_observed_days"] == 7
    assert result["change_percent"] == 20


def test_insufficient_hrv_does_not_fabricate_baseline():
    trend = recovery_trend([{"day": "2026-11-28", "value": 60}], date(2026, 11, 28))
    assert trend["baseline_median"] is None
    assert trend["difference"] is None
    assert trend["status"] == "insufficient_data"


def test_week_uses_athlete_timezone(db, settings):
    db.set_profile(AthleteProfile(timezone="Europe/Copenhagen"))
    activity = Activity(
        sport="running",
        start_time="2026-11-22T23:30:00Z",
        duration_s=1800,
        distance_m=5000,
        synthetic=True,
    )
    db.ingest(ImportBatch(activities=[activity]), b"timezone fixture", "csv")
    response = CoachService(settings).get_training_summary(7, "2026-11-29")
    assert response["data"]["weekly"][0]["week_start"] == "2026-11-23"
    assert response["data"]["weekly"][0]["sports"]["running"]["sessions"] == 1


def test_rolling_windows_do_not_mix_methods(db, settings, ride):
    run = Activity(
        sport="running",
        start_time="2026-11-23T12:00:00Z",
        duration_s=1800,
        avg_heart_rate_bpm=150,
        synthetic=True,
    )
    db.ingest(ImportBatch(activities=[ride, run]), b"mixed loads", "test")
    response = CoachService(settings).get_training_load("2026-11-28")
    groups = response["data"]["rolling_7_days"]["loads_by_method"]
    assert set(groups) == {"cycling_np_ftp_tss", "hr_reserve_duration_proxy"}


def test_pace_only_uses_paired_duration_and_distance(db, settings):
    rows = [
        Activity(
            sport="running",
            start_time=f"2026-11-{day}T10:00:00Z",
            duration_s=seconds,
            distance_m=distance,
            synthetic=True,
        )
        for day, seconds, distance in [(23, 1500, 5000), (24, 5000, None)]
    ]
    db.ingest(ImportBatch(activities=rows), b"paired", "csv")
    response = CoachService(settings).get_running_analysis(7, "2026-11-28")
    assert response["data"]["weekly"][0]["pace"]["value"] == 300


def test_recovery_series_kept_separate(db, settings):
    rows = [
        DailyMetric(day="2026-11-23", hrv_rmssd_ms=60, hrv_garmin_overnight_ms=55, synthetic=True)
    ]
    db.ingest(ImportBatch(daily_metrics=rows), b"two hrv types", "csv")
    response = CoachService(settings).get_recovery_metrics(7, "2026-11-28")
    assert response["data"]["hrv_rmssd_ms"]["observations"][0]["value"] == 60
    assert response["data"]["hrv_garmin_overnight_ms"]["observations"][0]["value"] == 55
    assert response["synthetic_data_present"]


def test_missing_distances_not_zero(db, settings):
    rows = [Activity(sport="swimming", start_time="2026-11-23T10:00:00Z", duration_s=1800)]
    db.ingest(ImportBatch(activities=rows), b"no distance", "csv")
    summary = CoachService(settings).get_training_summary(7, "2026-11-28")
    assert summary["data"]["weekly"][0]["sports"]["swimming"]["distance_m_observed"] is None


def test_sample_pagination(populated, settings):
    service = CoachService(settings)
    ident = service.get_recent_activities(as_of="2026-11-28")["data"][0]["id"]
    response = service.get_activity_details(ident, sample_limit=10)
    assert len(response["data"]["samples"]) == 10
    assert response["sample_pagination"]["next_offset"] == 10


def test_measured_zero_distance_is_preserved(db, settings):
    activity = Activity(
        sport="swimming",
        start_time="2026-11-23T10:00:00Z",
        duration_s=600,
        distance_m=0,
        synthetic=True,
    )
    db.ingest(ImportBatch(activities=[activity]), b"zero distance fixture", "csv")
    week = CoachService(settings).get_swimming_analysis(7, "2026-11-28")["data"]["weekly"][0]
    assert week["distance_m_observed"] == 0
    assert week["sessions_with_distance"] == 1
    assert week["pace"]["value"] is None


def test_data_quality_before_init(settings):
    assert (
        CoachService(settings).get_data_quality_status()["data"]["status"]
        == "not_initialized_or_unreadable"
    )


@pytest.mark.parametrize("day,hours", [("2026-03-29", 23), ("2026-10-25", 25)])
def test_calendar_windows_follow_dst(db, settings, day, hours):
    from garmin_ai_coach.models import utc_time

    db.set_profile(AthleteProfile(timezone="Europe/Copenhagen"))
    _, _, lower, upper, _ = CoachService(settings)._window(1, day)
    assert (utc_time(upper) - utc_time(lower)).total_seconds() == hours * 3600


@pytest.mark.parametrize("kwargs", [{"days": 367}, {"days": 0}, {"limit": 1001}, {"offset": -1}])
def test_bounds_enforced(db, settings, kwargs):
    from garmin_ai_coach.db import CoachError

    with pytest.raises(CoachError):
        CoachService(settings).get_recent_activities(**kwargs)
