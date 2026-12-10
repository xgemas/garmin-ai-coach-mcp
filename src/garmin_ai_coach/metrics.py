"""Pure analytics with explicit coverage, assumptions, units and missingness."""

from bisect import bisect_left
from datetime import timedelta
from math import sqrt
from statistics import mean, median
from typing import Any

from .models import AthleteProfile, utc_time


def metric(value: Any, unit: str, *, kind: str = "derived", **details: Any) -> dict[str, Any]:
    return {"value": value, "unit": unit, "kind": kind, **details}


def zones(
    samples: list[dict], field: str, bounds: list[float], timeline_s: float, max_gap_s: float
) -> dict[str, Any]:
    seconds = [0.0] * (len(bounds) + 1)
    for left, right in zip(samples, samples[1:], strict=False):
        dt = (utc_time(right["timestamp"]) - utc_time(left["timestamp"])).total_seconds()
        value = left.get(field)
        if value is not None and 0 < dt <= max_gap_s:
            seconds[bisect_left(bounds, value)] += dt
    observed = sum(seconds)
    return {
        "kind": "derived",
        "method": "time_weighted_left_sample; gaps excluded",
        "field": field,
        "upper_bounds": bounds,
        "zones": [{"zone": i + 1, "seconds": round(s, 2)} for i, s in enumerate(seconds)],
        "observed_seconds": round(observed, 2),
        "coverage_fraction": round(min(1, observed / timeline_s), 4) if timeline_s else None,
        "unobserved_seconds": max(0, round(timeline_s - observed, 2)),
        "timeline_includes_pauses": True,
    }


def decoupling(activity: dict, samples: list[dict], profile: AthleteProfile) -> dict[str, Any]:
    """Compare time-weighted power/HR in two halves of a sufficiently steady ride."""
    timeline = activity.get("elapsed_s") or activity["duration_s"]
    unavailable = {"value": None, "unit": "%", "kind": "derived"}
    if timeline < profile.decoupling_min_duration_s:
        return {
            **unavailable,
            "reason": "Activity is too short for the configured steady-ride check.",
        }
    if timeline > activity["duration_s"] * 1.05:
        return {**unavailable, "reason": "Substantial pauses; timer-state samples are unavailable."}
    halves = [{"time": 0.0, "power": 0.0, "hr": 0.0} for _ in range(2)]
    start = utc_time(activity["start_time"])
    midpoint = timeline / 2
    power_square = 0.0
    for left, right in zip(samples, samples[1:], strict=False):
        a = (utc_time(left["timestamp"]) - start).total_seconds()
        b = (utc_time(right["timestamp"]) - start).total_seconds()
        power, hr = left.get("power_w"), left.get("heart_rate_bpm")
        if power is None or hr is None or hr <= 0 or not 0 < b - a <= profile.max_sample_gap_s:
            continue
        for i, (lower, upper) in enumerate(((0, midpoint), (midpoint, timeline))):
            dt = max(0, min(b, upper) - max(a, lower))
            halves[i]["time"] += dt
            halves[i]["power"] += dt * power
            halves[i]["hr"] += dt * hr
            power_square += dt * power * power
    coverage = [h["time"] / midpoint for h in halves]
    if min(coverage) < profile.decoupling_min_coverage:
        return {
            **unavailable,
            "reason": "Insufficient simultaneous power and HR coverage in each half.",
            "half_coverage_fractions": coverage,
        }
    total_time = sum(h["time"] for h in halves)
    avg_power = sum(h["power"] for h in halves) / total_time
    if avg_power <= 0:
        return {**unavailable, "reason": "No positive power measurements."}
    cv = sqrt(max(0, power_square / total_time - avg_power**2)) / avg_power
    if cv > profile.decoupling_max_power_cv:
        return {
            **unavailable,
            "reason": "Power variability exceeds configured steady-ride threshold.",
            "power_coefficient_of_variation": round(cv, 4),
        }
    ratios = [h["power"] / h["hr"] for h in halves]
    if ratios[0] <= 0:
        return {**unavailable, "reason": "First half has no positive power."}
    return metric(
        round(100 * (ratios[0] - ratios[1]) / ratios[0], 3),
        "%",
        method="100 * (first_half_power_per_hr - second_half_power_per_hr) "
        "/ first_half_power_per_hr",
        half_coverage_fractions=[round(x, 4) for x in coverage],
        power_coefficient_of_variation=round(cv, 4),
        interpretation="Positive values mean reduced power per heartbeat in the second half.",
        limitations="Heat, terrain, hydration, fatigue and sensor quality can affect this metric.",
    )


def load_for_activity(activity: dict, profile: AthleteProfile) -> dict[str, Any]:
    if activity.get("training_load") is not None:
        return metric(
            activity["training_load"],
            "source_units",
            kind="reported",
            method=activity["training_load_method"],
        )
    npower = activity.get("normalized_power_w")
    ftp = profile.cycling_ftp_w
    if activity["sport"] == "cycling" and npower is not None and ftp:
        return metric(
            round(100 * activity["duration_s"] / 3600 * (npower / ftp) ** 2, 3),
            "TSS_estimate",
            kind="estimate",
            method="cycling_np_ftp_tss",
            ftp_w=ftp,
            limitation="Uses the current configured FTP, not historical FTP.",
        )
    hr = activity.get("avg_heart_rate_bpm")
    rest, maximum = profile.resting_hr_bpm, profile.max_hr_bpm
    if hr is not None and rest and maximum and rest <= hr <= maximum:
        reserve_fraction = (hr - rest) / (maximum - rest)
        return metric(
            round(activity["duration_s"] / 60 * reserve_fraction, 3),
            "arbitrary_units",
            kind="estimate",
            method="hr_reserve_duration_proxy",
            limitation="Duration minutes times mean HR reserve fraction; "
            "not Garmin load, TRIMP or TSS.",
        )
    return metric(
        None,
        "unknown",
        kind="estimate",
        method="unavailable",
        reason="No compatible reported load, NP+FTP, or mean HR+resting/max HR.",
    )


def recovery_trend(
    rows: list[dict],
    end: Any,
    *,
    baseline_days: int = 28,
    min_baseline: int = 14,
    min_recent: int = 3,
) -> dict[str, Any]:
    """A seven-day recent window vs a non-overlapping individual baseline."""
    recent_start = end - timedelta(days=6)
    baseline_start = recent_start - timedelta(days=baseline_days)
    recent = [r["value"] for r in rows if str(recent_start) <= r["day"] <= str(end)]
    baseline = [r["value"] for r in rows if str(baseline_start) <= r["day"] < str(recent_start)]
    valid = len(baseline) >= min_baseline and len(recent) >= min_recent
    base = median(baseline) if len(baseline) >= min_baseline else None
    current = median(recent) if len(recent) >= min_recent else None
    return {
        "kind": "derived",
        "method": "median; non-overlapping calendar windows",
        "baseline_start": str(baseline_start),
        "baseline_end": str(recent_start - timedelta(days=1)),
        "recent_start": str(recent_start),
        "recent_end": str(end),
        "baseline_observed_days": len(baseline),
        "recent_observed_days": len(recent),
        "baseline_median": base,
        "recent_median": current,
        "recent_mean": mean(recent) if recent else None,
        "difference": current - base if valid else None,
        "change_percent": round(100 * (current - base) / base, 2) if valid and base else None,
        "status": "sufficient_data" if valid else "insufficient_data",
        "missing_days_imputed": False,
    }
