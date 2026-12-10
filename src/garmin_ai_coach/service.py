"""Bounded read-only application service shared by CLI and MCP."""

import sqlite3
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .db import DAILY_TABLES, CoachError, Database, now_iso
from .metrics import decoupling, load_for_activity, metric, recovery_trend, zones
from .models import Sport, utc_time

SPORTS = ("swimming", "cycling", "running", "other")
UNITS = {
    "duration_s": "s",
    "elapsed_s": "s",
    "distance_m": "m",
    "power_w": "W",
    "heart_rate_bpm": "bpm",
    "speed_m_s": "m/s",
    "cadence_rpm": "rpm",
    "hrv_rmssd_ms": "ms",
    "hrv_garmin_overnight_ms": "ms",
    "resting_hr_bpm": "bpm",
    "sleep_duration_s": "s",
    "weight_kg": "kg",
}


class CoachService:
    MAX_ANALYSIS_ACTIVITIES = 20_000
    MAX_ANALYSIS_SAMPLES = 500_000

    def __init__(self, settings: Settings):
        self.settings = settings
        self.db = Database(settings.database_path)

    def _window(self, days: int, as_of: str | None) -> tuple[date, date, str, str, str]:
        if not 1 <= days <= 366:
            raise CoachError("days must be between 1 and 366.")
        zone_name = self.db.profile().timezone
        zone = ZoneInfo(zone_name)
        end = date.fromisoformat(as_of) if as_of else datetime.now(zone).date()
        start = end - timedelta(days=days - 1)
        lower = datetime.combine(start, time.min, zone).astimezone(UTC).isoformat()
        upper = (
            datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(UTC).isoformat()
        )
        return start, end, lower, upper, zone_name

    def _all(
        self, days: int, as_of: str | None, sport: Sport | None = None
    ) -> tuple[list[dict], dict]:
        start, end, lower, upper, timezone = self._window(days, as_of)
        rows, count = self.db.activities(
            lower, upper, limit=self.MAX_ANALYSIS_ACTIVITIES, sport=sport
        )
        if count > self.MAX_ANALYSIS_ACTIVITIES:
            raise CoachError("Too many activities for this analysis; request a shorter date range.")
        return rows, {
            "start_date": str(start),
            "end_date": str(end),
            "timezone": timezone,
            "day_assignment": "activity start date; cross-midnight sessions are not split",
        }

    def _envelope(self, data: Any, *, synthetic: bool = False, **meta: Any) -> dict[str, Any]:
        return {
            "generated_at": now_iso(),
            "synthetic_data_present": synthetic,
            "units": UNITS,
            **meta,
            "data": data,
        }

    def get_athlete_profile(self) -> dict[str, Any]:
        profile = self.db.profile()
        return self._envelope(
            profile.model_dump(mode="json"),
            kind="user_configured",
            units={
                **UNITS,
                "cycling_ftp_w": "W",
                "run_threshold_pace_s_km": "s/km",
                "vo2max_ml_kg_min": "mL/kg/min",
            },
        )

    def get_recent_activities(
        self,
        days: int = 28,
        limit: int = 25,
        offset: int = 0,
        sport: Sport | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
            raise CoachError("limit must be 1–100 and offset 0–1000000.")
        start, end, lower, upper, timezone = self._window(days, as_of)
        rows, total = self.db.activities(lower, upper, limit=limit, offset=offset, sport=sport)
        return self._envelope(
            rows,
            synthetic=any(r["synthetic"] for r in rows),
            start_date=str(start),
            end_date=str(end),
            timezone=timezone,
            pagination={
                "limit": limit,
                "offset": offset,
                "total": total,
                "next_offset": offset + limit if offset + limit < total else None,
            },
        )

    def get_activity_details(
        self,
        activity_id: str,
        sample_limit: int = 100,
        sample_offset: int = 0,
        lap_limit: int = 100,
        lap_offset: int = 0,
    ) -> dict[str, Any]:
        if not 1 <= sample_limit <= 1000 or not 0 <= sample_offset <= 2_000_000:
            raise CoachError("Invalid sample pagination; limit 1–1000.")
        if not 1 <= lap_limit <= 100 or not 0 <= lap_offset <= 1_000_000:
            raise CoachError("Invalid lap pagination; limit 1–100.")
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM activities WHERE id=?", (activity_id,)).fetchone()
            if not row:
                raise CoachError("Activity not found.")
            activity = dict(row)
            lap_count = conn.execute(
                "SELECT count(*) FROM activity_laps WHERE activity_id=?", (activity_id,)
            ).fetchone()[0]
            laps = [
                dict(r)
                for r in conn.execute(
                    "SELECT lap_index,start_time,duration_s,distance_m,"
                    "avg_heart_rate_bpm,avg_power_w "
                    "FROM activity_laps WHERE activity_id=? ORDER BY lap_index LIMIT ? OFFSET ?",
                    (activity_id, lap_limit, lap_offset),
                )
            ]
            sources = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT r.format FROM raw_sources r JOIN activity_sources s "
                    "ON s.source_sha256=r.sha256 WHERE s.activity_id=?",
                    (activity_id,),
                )
            ]
        samples, count = self.db.samples(activity_id, limit=sample_limit, offset=sample_offset)
        return self._envelope(
            {"activity": activity, "laps": laps, "samples": samples, "source_formats": sources},
            synthetic=bool(activity["synthetic"]),
            sample_pagination={
                "total": count,
                "limit": sample_limit,
                "offset": sample_offset,
                "next_offset": sample_offset + sample_limit
                if sample_offset + sample_limit < count
                else None,
            },
            lap_pagination={
                "total": lap_count,
                "limit": lap_limit,
                "offset": lap_offset,
                "next_offset": lap_offset + lap_limit
                if lap_offset + lap_limit < lap_count
                else None,
            },
        )

    def get_training_summary(self, days: int = 28, as_of: str | None = None) -> dict[str, Any]:
        rows, window = self._all(days, as_of)
        zone = ZoneInfo(window["timezone"])
        weekly: dict[str, dict] = {}
        active_days = set()
        for row in rows:
            day = utc_time(row["start_time"]).astimezone(zone).date()
            active_days.add(day)
            monday = str(day - timedelta(days=day.weekday()))
            week = weekly.setdefault(monday, {})
            stat = week.setdefault(
                row["sport"],
                {
                    "sessions": 0,
                    "duration_s": 0,
                    "distance_m_observed": 0,
                    "sessions_with_distance": 0,
                },
            )
            stat["sessions"] += 1
            stat["duration_s"] += row["duration_s"]
            if row["distance_m"] is not None:
                stat["distance_m_observed"] += row["distance_m"]
                stat["sessions_with_distance"] += 1
        first, last = (
            date.fromisoformat(window["start_date"]),
            date.fromisoformat(window["end_date"]),
        )
        monday = first - timedelta(days=first.weekday())
        while monday <= last:
            week = weekly.setdefault(str(monday), {})
            for sport in SPORTS:
                week.setdefault(
                    sport,
                    {
                        "sessions": 0,
                        "duration_s": 0,
                        "distance_m_observed": None,
                        "sessions_with_distance": 0,
                    },
                )
                if week[sport]["sessions_with_distance"] == 0:
                    week[sport]["distance_m_observed"] = None
            monday += timedelta(days=7)
        longest = gap = 0
        for n in range(days):
            if first + timedelta(days=n) not in active_days:
                gap += 1
                longest = max(longest, gap)
            else:
                gap = 0
        return self._envelope(
            {
                "weekly": [{"week_start": key, "sports": weekly[key]} for key in sorted(weekly)],
                "frequency": metric(round(len(rows) * 7 / days, 2), "sessions/week"),
                "consistency": {
                    "logged_training_days": len(active_days),
                    "calendar_days": days,
                    "logged_day_fraction": round(len(active_days) / days, 4),
                    "longest_gap_without_logged_activity_days": longest,
                    "missing_log_days_are_not_assumed_rest_days": True,
                },
                "duration_provenance": {
                    kind: sum(r["duration_kind"] == kind for r in rows)
                    for kind in ("measured", "derived")
                },
                "kind": "derived",
                "coverage": "Imported activities only; missing exports are unknown.",
            },
            synthetic=any(r["synthetic"] for r in rows),
            window=window,
        )

    def get_recovery_metrics(self, days: int = 35, as_of: str | None = None) -> dict[str, Any]:
        start, end, _, _, timezone = self._window(days, as_of)
        profile = self.db.profile()
        baseline_start = end - timedelta(days=profile.hrv_baseline_days + 6)
        daily = self.db.daily(str(min(start, baseline_start)), str(end))
        result: dict[str, Any] = {}
        synthetic = False
        for field, rows in daily.items():
            synthetic |= any(r["synthetic"] for r in rows)
            result[field] = {
                "unit": UNITS[field],
                "kind": "measured",
                "observations": [r for r in rows if r["day"] >= str(start)],
                "trend": recovery_trend(
                    rows,
                    end,
                    baseline_days=profile.hrv_baseline_days,
                    min_baseline=profile.hrv_baseline_min_days,
                    min_recent=profile.hrv_recent_min_days,
                ),
            }
        result["coaching_context"] = {
            "recently_returned_from_illness": profile.recently_returned_from_illness,
            "interpretation": "Descriptive trends only; these metrics do not establish "
            "readiness or diagnose illness.",
            "hrv_series": "Manual RMSSD and Garmin overnight HRV use separate baselines.",
        }
        return self._envelope(
            result, synthetic=synthetic, start_date=str(start), end_date=str(end), timezone=timezone
        )

    def get_cycling_analysis(
        self, days: int = 28, as_of: str | None = None, limit: int = 20, offset: int = 0
    ) -> dict[str, Any]:
        page = self.get_recent_activities(days, limit, offset, "cycling", as_of)
        profile = self.db.profile()
        result = []
        budget = self.MAX_ANALYSIS_SAMPLES
        for row in page["data"]:
            samples, count = self.db.samples(row["id"], limit=budget + 1)
            budget -= count
            if budget < 0:
                raise CoachError(
                    "Cycling sample analysis limit exceeded; reduce activity page size."
                )
            timeline = row.get("elapsed_s") or row["duration_s"]
            power_zones = (
                zones(
                    samples,
                    "power_w",
                    [profile.cycling_ftp_w * r for r in profile.power_zone_upper_ftp_ratios],
                    timeline,
                    profile.max_sample_gap_s,
                )
                if profile.cycling_ftp_w
                else {"value": None, "reason": "Configure cycling FTP to calculate zones."}
            )
            result.append(
                {
                    "activity_id": row["id"],
                    "start_time": row["start_time"],
                    "avg_power_w": row["avg_power_w"],
                    "ftp_w": profile.cycling_ftp_w,
                    "power_zones": power_zones,
                    "decoupling": decoupling(row, samples, profile),
                    "load": load_for_activity(row, profile),
                }
            )
        return self._envelope(
            result,
            synthetic=page["synthetic_data_present"],
            pagination=page["pagination"],
            ftp_basis="current configured FTP",
            kind="derived",
        )

    def _sport_analysis(self, sport: Sport, days: int, as_of: str | None) -> dict[str, Any]:
        rows, window = self._all(days, as_of, sport)
        zone = ZoneInfo(window["timezone"])
        weekly: dict[str, list] = defaultdict(list)
        sample_budget = self.MAX_ANALYSIS_SAMPLES
        profile = self.db.profile()
        zone_seconds = [0.0] * (len(profile.hr_zone_upper_max_ratios) + 1)
        observed_s = timeline_s = 0.0
        for row in rows:
            day = utc_time(row["start_time"]).astimezone(zone).date()
            weekly[str(day - timedelta(days=day.weekday()))].append(row)
            if sport == "running" and profile.max_hr_bpm:
                samples, count = self.db.samples(row["id"], limit=sample_budget + 1)
                sample_budget -= count
                if sample_budget < 0:
                    raise CoachError("Running sample analysis limit exceeded; reduce date range.")
                timeline = row.get("elapsed_s") or row["duration_s"]
                z = zones(
                    samples,
                    "heart_rate_bpm",
                    [profile.max_hr_bpm * r for r in profile.hr_zone_upper_max_ratios],
                    timeline,
                    profile.max_sample_gap_s,
                )
                for index, item in enumerate(z["zones"]):
                    zone_seconds[index] += item["seconds"]
                observed_s += z["observed_seconds"]
                timeline_s += timeline
        result = []
        for monday, week in sorted(weekly.items()):
            distance_known = [r for r in week if r["distance_m"] is not None]
            paired = [r for r in week if r["distance_m"] is not None and r["distance_m"] > 0]
            dist = sum(r["distance_m"] for r in paired)
            timed = sum(r["duration_s"] for r in paired)
            hr_rows = [r for r in week if r["avg_heart_rate_bpm"] is not None]
            hr_duration = sum(r["duration_s"] for r in hr_rows)
            result.append(
                {
                    "week_start": monday,
                    "sessions": len(week),
                    "duration_s": sum(r["duration_s"] for r in week),
                    "distance_m_observed": sum(r["distance_m"] for r in distance_known)
                    if distance_known
                    else None,
                    "sessions_with_distance": len(distance_known),
                    "pace": metric(
                        round(timed / dist * (100 if sport == "swimming" else 1000), 2)
                        if dist
                        else None,
                        "s/100m" if sport == "swimming" else "s/km",
                    ),
                    "duration_weighted_hr": metric(
                        sum(r["avg_heart_rate_bpm"] * r["duration_s"] for r in hr_rows)
                        / hr_duration
                        if hr_duration
                        else None,
                        "bpm",
                    ),
                    "hr_covered_duration_s": hr_duration,
                }
            )
        extra = {}
        if sport == "running":
            extra["hr_intensity_distribution"] = {
                "kind": "derived",
                "basis": "configured maximum HR ratios; current profile",
                "max_hr_bpm": profile.max_hr_bpm,
                "upper_ratios": profile.hr_zone_upper_max_ratios,
                "zone_seconds": zone_seconds if profile.max_hr_bpm else None,
                "observed_seconds": observed_s,
                "timeline_seconds": timeline_s,
                "coverage_fraction": observed_s / timeline_s if timeline_s else None,
            }
        return self._envelope(
            {"weekly": result, **extra},
            kind="derived",
            window=window,
            synthetic=any(r["synthetic"] for r in rows),
            limitations="Pace/HR trends are not adjusted for terrain, weather, intervals "
            "or pool/open-water conditions.",
        )

    def get_running_analysis(self, days: int = 28, as_of: str | None = None) -> dict[str, Any]:
        return self._sport_analysis("running", days, as_of)

    def get_swimming_analysis(self, days: int = 28, as_of: str | None = None) -> dict[str, Any]:
        return self._sport_analysis("swimming", days, as_of)

    def get_training_load(self, as_of: str | None = None) -> dict[str, Any]:
        rows, window = self._all(28, as_of)
        profile = self.db.profile()
        zone = ZoneInfo(window["timezone"])
        end = date.fromisoformat(window["end_date"])
        result = {}
        for days in (7, 28):
            selected = [
                r
                for r in rows
                if utc_time(r["start_time"]).astimezone(zone).date()
                >= end - timedelta(days=days - 1)
            ]
            groups: dict[str, dict] = {}
            missing = 0
            for row in selected:
                load = load_for_activity(row, profile)
                if load["value"] is None:
                    missing += 1
                    continue
                key = load["method"]
                group = groups.setdefault(
                    key, {"value": 0, "unit": load["unit"], "kind": load["kind"], "sessions": 0}
                )
                group["value"] += load["value"]
                group["sessions"] += 1
            result[f"rolling_{days}_days"] = {
                "loads_by_method": groups,
                "sessions": len(selected),
                "sessions_without_load": missing,
                "observed_duration": metric(sum(r["duration_s"] for r in selected), "s"),
                "completeness": "Unknown; only imported activities are represented.",
            }
        return self._envelope(
            result,
            synthetic=any(r["synthetic"] for r in rows),
            window=window,
            limitations="Different load methods are never summed together. "
            "No fitness, fatigue or injury prediction.",
        )

    def get_data_quality_status(self) -> dict[str, Any]:
        try:
            with self.db.read() as conn:
                activity_count = conn.execute("SELECT count(*) FROM activities").fetchone()[0]
                latest = conn.execute("SELECT max(start_time) FROM activities").fetchone()[0]
                synthetic = conn.execute(
                    "SELECT count(*) FROM activities WHERE synthetic=1"
                ).fetchone()[0]
                sample_count = conn.execute("SELECT count(*) FROM activity_samples").fetchone()[0]
                with_samples = conn.execute(
                    "SELECT count(DISTINCT activity_id) FROM activity_samples"
                ).fetchone()[0]
                missing = dict(
                    conn.execute(
                        "SELECT 'distance_m',count(*) FROM activities "
                        "WHERE distance_m IS NULL UNION ALL "
                        "SELECT 'avg_heart_rate_bpm',count(*) FROM activities "
                        "WHERE avg_heart_rate_bpm IS NULL UNION ALL "
                        "SELECT 'avg_power_w',count(*) FROM activities "
                        "WHERE sport='cycling' AND avg_power_w IS NULL"
                    ).fetchall()
                )
                daily = {}
                for key, table in DAILY_TABLES.items():
                    count, latest_day = conn.execute(
                        f"SELECT count(*),max(day) FROM {table}"
                    ).fetchone()
                    daily[key] = {"observed_days": count, "latest_day": latest_day}
                synthetic_daily = sum(
                    conn.execute(f"SELECT count(*) FROM {table} WHERE synthetic=1").fetchone()[0]
                    for table in DAILY_TABLES.values()
                )
                history = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id,provider,status,completed_at,activities_added,activities_merged,"
                        "daily_values_added,warning_count,error_code FROM sync_history "
                        "ORDER BY id DESC LIMIT 10"
                    )
                ]
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                last_live = conn.execute(
                    "SELECT max(completed_at) FROM sync_history WHERE provider='garmin_personal' "
                    "AND status IN ('completed','duplicate')"
                ).fetchone()[0]
        except (sqlite3.DatabaseError, CoachError):
            return self._envelope({"status": "not_initialized_or_unreadable", "activities": None})
        return self._envelope(
            {
                "status": "ready",
                "schema_version": version,
                "activities": activity_count,
                "latest_activity_utc": latest,
                "activity_samples": sample_count,
                "activities_with_samples": with_samples,
                "missing_activity_measurements": missing,
                "daily_metrics": daily,
                "synthetic_activities": synthetic,
                "synthetic_daily_values": synthetic_daily,
                "recent_syncs": history,
                "official_provider_configured": bool(
                    self.settings.garmin_enabled and self.settings.garmin_personal_api_key
                ),
                "official_live_access_verified": last_live is not None,
                "official_access_last_verified_at": last_live,
                "coverage": "Unknown outside imported files or completed sync windows.",
            },
            synthetic=bool(synthetic or synthetic_daily),
        )
