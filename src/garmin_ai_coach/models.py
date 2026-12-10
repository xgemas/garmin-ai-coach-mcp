"""Validated canonical records. Missing measurements remain None."""

import math
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Sport = Literal["swimming", "cycling", "running", "other"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def sport_name(value: str) -> Sport:
    value = value.lower().strip().replace("_", " ")
    if any(s in value for s in ("swim", "lap swimming", "open water")):
        return "swimming"
    if any(s in value for s in ("bik", "cycl", "bici", "virtual ride")):
        return "cycling"
    if any(s in value for s in ("run", "treadmill", "trail")):
        return "running"
    return "other"


def utc_time(value: str | datetime) -> datetime:
    result = (
        datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    )
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("A timestamp must include a UTC offset; local times require a timezone.")
    return result.astimezone(UTC)


class Sample(Record):
    timestamp: datetime
    heart_rate_bpm: float | None = Field(None, ge=20, le=260)
    power_w: float | None = Field(None, ge=0, le=3000)
    speed_m_s: float | None = Field(None, ge=0, le=50)
    distance_m: float | None = Field(None, ge=0)
    cadence_rpm: float | None = Field(None, ge=0, le=300)

    _utc = field_validator("timestamp", mode="before")(utc_time)


class Lap(Record):
    index: int = Field(ge=0)
    start_time: datetime
    duration_s: float = Field(ge=0)
    distance_m: float | None = Field(None, ge=0)
    avg_heart_rate_bpm: float | None = Field(None, ge=20, le=260)
    avg_power_w: float | None = Field(None, ge=0, le=3000)

    _utc = field_validator("start_time", mode="before")(utc_time)


class Activity(Record):
    external_id: str | None = Field(None, max_length=200)
    sport: Sport
    start_time: datetime
    original_timezone: str = "UTC"
    duration_s: float = Field(gt=0, le=7 * 86400)
    duration_kind: Literal["measured", "derived"] = "measured"
    elapsed_s: float | None = Field(None, gt=0, le=7 * 86400)
    distance_m: float | None = Field(None, ge=0)
    distance_kind: Literal["measured", "derived", "estimate"] = "measured"
    avg_heart_rate_bpm: float | None = Field(None, ge=20, le=260)
    avg_power_w: float | None = Field(None, ge=0, le=3000)
    normalized_power_w: float | None = Field(None, ge=0, le=3000)
    training_load: float | None = Field(None, ge=0)
    training_load_method: str | None = Field(None, min_length=1, max_length=100)
    synthetic: bool = False
    samples: list[Sample] = Field(default_factory=list)
    laps: list[Lap] = Field(default_factory=list)

    _utc = field_validator("start_time", mode="before")(utc_time)

    @model_validator(mode="after")
    def consistent(self) -> "Activity":
        ZoneInfo(self.original_timezone)
        if (self.training_load is None) != (self.training_load_method is None):
            raise ValueError("Training load must have an explicit method and value.")
        timestamps = [s.timestamp for s in self.samples]
        if timestamps != sorted(set(timestamps)):
            raise ValueError("Samples must have unique increasing timestamps.")
        horizon = self.elapsed_s if self.elapsed_s is not None else self.duration_s
        if self.elapsed_s is not None and self.elapsed_s + 1 < self.duration_s:
            raise ValueError("Elapsed duration cannot be shorter than active duration.")
        if any(
            (t - self.start_time).total_seconds() < 0
            or (t - self.start_time).total_seconds() > horizon + 1
            for t in timestamps
        ):
            raise ValueError("Sample timestamps must lie within the activity.")
        if len({lap.index for lap in self.laps}) != len(self.laps):
            raise ValueError("Lap indices must be unique.")
        return self


class DailyMetric(Record):
    day: date
    hrv_rmssd_ms: float | None = Field(None, gt=0, le=500)
    hrv_garmin_overnight_ms: float | None = Field(None, gt=0, le=500)
    resting_hr_bpm: float | None = Field(None, ge=20, le=160)
    sleep_duration_s: float | None = Field(None, ge=0, le=86400)
    weight_kg: float | None = Field(None, ge=20, le=400)
    synthetic: bool = False

    @model_validator(mode="after")
    def has_measurement(self) -> "DailyMetric":
        if all(
            getattr(self, field) is None
            for field in (
                "hrv_rmssd_ms",
                "hrv_garmin_overnight_ms",
                "resting_hr_bpm",
                "sleep_duration_s",
                "weight_kg",
            )
        ):
            raise ValueError("A daily record requires at least one measured value.")
        return self


class RaceGoal(Record):
    name: str = Field(min_length=1, max_length=200)
    race_date: date
    distance: Literal["70.3", "140.6", "other"]


class AthleteProfile(Record):
    age_years: int | None = Field(None, ge=16, le=100)
    sex: Literal["male", "female", "unspecified"] = "unspecified"
    weight_kg: float | None = Field(None, ge=20, le=400)
    cycling_ftp_w: float | None = Field(None, gt=0, le=1000)
    run_threshold_pace_s_km: float | None = Field(None, gt=0)
    run_threshold_hr_bpm: float | None = Field(None, ge=20, le=260)
    resting_hr_bpm: float | None = Field(None, ge=20, le=160)
    max_hr_bpm: float | None = Field(None, ge=40, le=260)
    vo2max_ml_kg_min: float | None = Field(None, gt=0, le=100)
    weekly_target_hours: float | None = Field(None, gt=0, le=60)
    timezone: str = "UTC"
    recently_returned_from_illness: bool = False
    schedule_constraints: dict[str, str] = Field(default_factory=dict)
    race_goals: list[RaceGoal] = Field(default_factory=list)
    # Algorithm choices are configurable and returned with derived metrics.
    power_zone_upper_ftp_ratios: list[float] = Field(
        default_factory=lambda: [0.55, 0.75, 0.90, 1.05, 1.20, 1.50]
    )
    hr_zone_upper_max_ratios: list[float] = Field(default_factory=lambda: [0.60, 0.70, 0.80, 0.90])
    hrv_baseline_days: int = Field(28, ge=14, le=90)
    hrv_baseline_min_days: int = Field(14, ge=7, le=90)
    hrv_recent_min_days: int = Field(3, ge=1, le=7)
    max_sample_gap_s: float = Field(30, ge=1, le=120)
    decoupling_min_duration_s: float = Field(1800, ge=600)
    decoupling_min_coverage: float = Field(0.80, ge=0.5, le=1)
    decoupling_max_power_cv: float = Field(0.15, gt=0, le=0.5)

    @model_validator(mode="after")
    def validate_profile(self) -> "AthleteProfile":
        ZoneInfo(self.timezone)
        for bounds in (self.power_zone_upper_ftp_ratios, self.hr_zone_upper_max_ratios):
            if (
                not bounds
                or len(bounds) > 10
                or bounds != sorted(set(bounds))
                or any(not math.isfinite(x) or x <= 0 for x in bounds)
            ):
                raise ValueError("Zone bounds must be finite, positive and strictly increasing.")
        if self.hrv_baseline_min_days > self.hrv_baseline_days:
            raise ValueError("HRV minimum cannot exceed baseline length.")
        if self.resting_hr_bpm and self.max_hr_bpm and self.resting_hr_bpm >= self.max_hr_bpm:
            raise ValueError("Resting heart rate must be lower than maximum heart rate.")
        return self


class ImportBatch(Record):
    activities: list[Activity] = Field(default_factory=list)
    daily_metrics: list[DailyMetric] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
