"""Bounded FIT/TCX/GPX/CSV parsing. No network access or account authentication."""

import csv
import io
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from defusedxml import ElementTree
from garmin_fit_sdk import Decoder, Stream
from garmin_fit_sdk.crc_calculator import CrcCalculator

from .config import Settings
from .db import CoachError, Database
from .models import Activity, DailyMetric, ImportBatch, Lap, Sample, Sport, sport_name, utc_time


def timestamp(value: str, timezone: str | None = None) -> datetime:
    """Resolve explicit offsets, or reject ambiguous/nonexistent local wall times."""
    value = value.strip()
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo:
        return result.astimezone(UTC)
    if timezone is None:
        raise ValueError("Local timestamps require --timezone; UTC offsets are preferred.")
    zone = ZoneInfo(timezone)
    candidates = {
        local.astimezone(UTC)
        for fold in (0, 1)
        if (local := result.replace(tzinfo=zone, fold=fold))
        .astimezone(UTC)
        .astimezone(zone)
        .replace(tzinfo=None)
        == result
    }
    if len(candidates) != 1:
        raise ValueError("Ambiguous or nonexistent local time; provide an explicit UTC offset.")
    return candidates.pop()


def number(value: Any) -> float | None:
    if value is None or str(value).strip() in ("", "--", "null", "None"):
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Measurements must be finite.")
    return result


def duration(value: Any) -> float:
    if value is None:
        raise ValueError("Duration is required.")
    parts = str(value).strip().split(":")
    if len(parts) > 3:
        raise ValueError("Invalid duration.")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


def synthetic_flag(value: str | None) -> bool:
    if value in (None, "", "false", "False", "0"):
        return False
    if value in ("true", "True", "1"):
        return True
    raise ValueError("synthetic must be true or false.")


def parse_csv(
    raw: bytes,
    *,
    timezone: str | None = None,
    distance_unit: str | None = None,
    max_rows: int = 200_000,
) -> ImportBatch:
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    fields = set(reader.fieldnames or [])
    batch = ImportBatch()
    daily = "day" in fields
    garmin = {"Activity Type", "Date", "Time"} <= fields
    if not daily and not garmin and not {"sport", "start_time", "duration_s"} <= fields:
        raise ValueError("Unrecognized CSV schema. See docs/IMPORT_FORMATS.md.")
    if garmin and "Distance" in fields and distance_unit is None:
        raise ValueError("Garmin's Distance column requires --distance-unit m, km, or mi.")
    for index, row in enumerate(reader):
        if index >= max_rows:
            raise ValueError("CSV row limit exceeded.")
        if None in row:
            raise ValueError("Malformed CSV row.")
        if daily:
            values = {
                k: number(row.get(k))
                for k in ("hrv_rmssd_ms", "resting_hr_bpm", "sleep_duration_s", "weight_kg")
            }
            batch.daily_metrics.append(
                DailyMetric(
                    day=row["day"], **values, synthetic=synthetic_flag(row.get("synthetic"))
                )
            )
        elif garmin:
            distance = number(row.get("Distance"))
            if distance is not None:
                distance *= {"m": 1, "km": 1000, "mi": 1609.344}[distance_unit]
            batch.activities.append(
                Activity(
                    external_id=row.get("Activity ID"),
                    sport=sport_name(row["Activity Type"]),
                    start_time=timestamp(row["Date"], timezone),
                    original_timezone=timezone or "UTC",
                    duration_s=duration(row["Time"]),
                    distance_m=distance,
                    avg_heart_rate_bpm=number(row.get("Avg HR")),
                    avg_power_w=number(row.get("Avg Power")),
                )
            )
        else:
            values = {
                k: number(row.get(k))
                for k in (
                    "distance_m",
                    "avg_heart_rate_bpm",
                    "avg_power_w",
                    "normalized_power_w",
                    "elapsed_s",
                    "training_load",
                )
            }
            batch.activities.append(
                Activity(
                    external_id=row.get("external_id") or None,
                    sport=sport_name(row["sport"]),
                    start_time=timestamp(row["start_time"], timezone),
                    original_timezone=timezone or "UTC",
                    duration_s=duration(row["duration_s"]),
                    **values,
                    training_load_method=row.get("training_load_method") or None,
                    synthetic=synthetic_flag(row.get("synthetic")),
                )
            )
    if not batch.activities and not batch.daily_metrics:
        raise ValueError("CSV contains no records.")
    return batch


def local_tag(element: Any) -> str:
    return element.tag.rsplit("}", 1)[-1]


def text(element: Any, tag: str) -> str | None:
    for child in element:
        if local_tag(child) == tag:
            return child.text
    return None


def nested_text(element: Any, tag: str) -> str | None:
    return next((child.text for child in element.iter() if local_tag(child) == tag), None)


def parse_tcx(raw: bytes, *, max_rows: int = 200_000) -> ImportBatch:
    root = ElementTree.fromstring(raw)
    batch = ImportBatch()
    remaining = max_rows
    for node in root.iter():
        if local_tag(node) != "Activity":
            continue
        samples: dict[datetime, Sample] = {}
        laps: list[Lap] = []
        for lap_node in node:
            if local_tag(lap_node) != "Lap":
                continue
            lap_start = timestamp(lap_node.attrib["StartTime"])
            laps.append(
                Lap(
                    index=len(laps),
                    start_time=lap_start,
                    duration_s=duration(text(lap_node, "TotalTimeSeconds")),
                    distance_m=number(text(lap_node, "DistanceMeters")),
                    avg_heart_rate_bpm=number(
                        nested_text(
                            next(
                                (x for x in lap_node if local_tag(x) == "AverageHeartRateBpm"), []
                            ),
                            "Value",
                        )
                    )
                    if any(local_tag(x) == "AverageHeartRateBpm" for x in lap_node)
                    else None,
                )
            )
            for point in lap_node.iter():
                if local_tag(point) != "Trackpoint":
                    continue
                remaining -= 1
                if remaining < 0:
                    raise ValueError("TCX sample limit exceeded.")
                at = text(point, "Time")
                if at is None:
                    continue
                hr_node = next((x for x in point if local_tag(x) == "HeartRateBpm"), None)
                hr = text(hr_node, "Value") if hr_node is not None else None
                sample = Sample(
                    timestamp=timestamp(at),
                    heart_rate_bpm=number(hr),
                    power_w=number(nested_text(point, "Watts")),
                    speed_m_s=number(nested_text(point, "Speed")),
                    distance_m=number(text(point, "DistanceMeters")),
                    cadence_rpm=number(text(point, "Cadence")),
                )
                if sample.timestamp in samples and sample != samples[sample.timestamp]:
                    raise ValueError("Conflicting TCX samples share a timestamp.")
                samples[sample.timestamp] = sample
        if not laps:
            raise ValueError("TCX activity is missing lap duration information.")
        start = min(lap.start_time for lap in laps)
        duration_s = sum(lap.duration_s for lap in laps)
        ordered = sorted(samples.values(), key=lambda s: s.timestamp)
        elapsed = (
            max(duration_s, (ordered[-1].timestamp - start).total_seconds())
            if ordered
            else duration_s
        )
        distances = [lap.distance_m for lap in laps]
        batch.activities.append(
            Activity(
                external_id=text(node, "Id"),
                sport=sport_name(node.attrib.get("Sport", "other")),
                start_time=start,
                duration_s=duration_s,
                elapsed_s=elapsed,
                distance_m=sum(distances) if all(d is not None for d in distances) else None,
                samples=ordered,
                laps=laps,
            )
        )
    if not batch.activities:
        raise ValueError("TCX file contains no timed activities.")
    return batch


def parse_gpx(raw: bytes, *, sport: Sport | None = None, max_rows: int = 200_000) -> ImportBatch:
    root = ElementTree.fromstring(raw)
    batch = ImportBatch(
        warnings=[
            "GPX duration is derived elapsed time, including pauses; active time is unavailable.",
            "GPX distance is a derived 2D great-circle estimate, excluding segment gaps.",
        ]
    )
    remaining = max_rows
    for track in root:
        if local_tag(track) != "trk":
            continue
        samples: list[Sample] = []
        distance_m = 0.0
        have_coordinates = False
        all_coordinates = True
        for segment in track:
            if local_tag(segment) != "trkseg":
                continue
            previous = None
            for point in segment:
                if local_tag(point) != "trkpt":
                    continue
                remaining -= 1
                if remaining < 0:
                    raise ValueError("GPX sample limit exceeded.")
                at = text(point, "time")
                if at is None:
                    raise ValueError(
                        "Untimed GPX routes cannot be imported as completed activities."
                    )
                if "lat" in point.attrib and "lon" in point.attrib:
                    lat, lon = float(point.attrib["lat"]), float(point.attrib["lon"])
                    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                        raise ValueError("Invalid GPX coordinates.")
                    coordinates = tuple(map(math.radians, (lat, lon)))
                    if previous:
                        dlat, dlon = coordinates[0] - previous[0], coordinates[1] - previous[1]
                        a = (
                            math.sin(dlat / 2) ** 2
                            + math.cos(previous[0])
                            * math.cos(coordinates[0])
                            * math.sin(dlon / 2) ** 2
                        )
                        distance_m += 6371008.8 * 2 * math.asin(min(1, math.sqrt(a)))
                    previous = coordinates
                    have_coordinates = True
                else:
                    previous = None
                    all_coordinates = False
                samples.append(
                    Sample(
                        timestamp=timestamp(at),
                        heart_rate_bpm=number(nested_text(point, "hr")),
                        cadence_rpm=number(nested_text(point, "cad")),
                        power_w=number(nested_text(point, "power")),
                    )
                )
        if len(samples) < 2:
            raise ValueError("GPX tracks need at least two timed points.")
        # Do not sort malformed tracks: Sample validation rejects reversed or duplicate timestamps.
        elapsed = (samples[-1].timestamp - samples[0].timestamp).total_seconds()
        resolved_sport = sport or sport_name(text(track, "type") or "other")
        batch.activities.append(
            Activity(
                sport=resolved_sport,
                start_time=samples[0].timestamp,
                duration_s=elapsed,
                duration_kind="derived",
                distance_kind="estimate",
                elapsed_s=elapsed,
                distance_m=distance_m if have_coordinates and all_coordinates else None,
                samples=samples,
            )
        )
    if not batch.activities:
        raise ValueError("GPX contains no tracks.")
    return batch


def parse_fit(raw: bytes, *, max_rows: int = 200_000) -> ImportBatch:
    if not Decoder(Stream.from_byte_array(bytearray(raw))).check_integrity():
        # Garmin permits 0x0000 for the optional 14-byte header CRC. The SDK
        # integrity helper rejects it, even when the mandatory full-file CRC passes.
        # Accept only this documented case, with an exact length and valid file CRC.
        optional_header_crc = (
            len(raw) >= 16
            and raw[0] == 14
            and raw[8:12] == b".FIT"
            and raw[12:14] == b"\x00\x00"
            and len(raw) == 14 + int.from_bytes(raw[4:8], "little") + 2
            and CrcCalculator.calculate_crc(raw, 0, len(raw) - 2)
            == int.from_bytes(raw[-2:], "little")
        )
        if not optional_header_crc:
            raise ValueError("Invalid FIT signature or CRC.")
    # Integrity checking consumes the SDK stream; decoding requires a fresh stream.
    decoder = Decoder(Stream.from_byte_array(bytearray(raw)))
    messages, errors = decoder.read(enable_crc_check=True)
    if errors:
        raise ValueError("FIT decoding failed; no partial data was imported.")
    records = messages.get("record_mesgs", [])
    if len(records) > max_rows:
        raise ValueError("FIT sample limit exceeded.")
    invalid_hr = 0

    def fit_hr(value: Any) -> float | None:
        nonlocal invalid_hr
        if value is None:
            return None
        try:
            measurement = float(value)
            if math.isfinite(measurement) and 20 <= measurement <= 260:
                return measurement
        except (TypeError, ValueError):
            pass
        invalid_hr += 1
        return None

    samples: list[Sample] = []
    for record in records:
        if record.get("timestamp") is None:
            continue
        samples.append(
            Sample(
                timestamp=record["timestamp"],
                heart_rate_bpm=fit_hr(record.get("heart_rate")),
                power_w=record.get("power"),
                distance_m=record.get("distance"),
                speed_m_s=record.get("enhanced_speed", record.get("speed")),
                cadence_rpm=record.get("cadence"),
            )
        )
    laps = messages.get("lap_mesgs", [])
    batch = ImportBatch()
    for session in messages.get("session_mesgs", []):
        start = utc_time(session["start_time"])
        # Some Garmin files stamp the session message with its start time.
        # Elapsed duration defines the wall-clock window, including pauses.
        elapsed = session.get("total_elapsed_time")
        timer = session.get("total_timer_time")
        end = (
            start + timedelta(seconds=elapsed)
            if elapsed is not None
            else max(utc_time(session["timestamp"]), start + timedelta(seconds=timer or 0))
        )
        selected = [s for s in samples if start <= s.timestamp <= end + timedelta(seconds=1)]
        selected_laps = [
            lap
            for lap in laps
            if lap.get("start_time") and start <= utc_time(lap["start_time"]) < end
        ]
        batch.activities.append(
            Activity(
                sport=sport_name(session.get("sport", "other")),
                start_time=start,
                duration_s=session.get("total_timer_time", session.get("total_elapsed_time")),
                elapsed_s=session.get("total_elapsed_time"),
                distance_m=session.get("total_distance"),
                avg_heart_rate_bpm=fit_hr(session.get("avg_heart_rate")),
                avg_power_w=session.get("avg_power"),
                normalized_power_w=session.get("normalized_power"),
                samples=selected,
                laps=[
                    Lap(
                        index=i,
                        start_time=lap["start_time"],
                        duration_s=lap.get("total_timer_time", lap.get("total_elapsed_time")),
                        distance_m=lap.get("total_distance"),
                        avg_power_w=lap.get("avg_power"),
                        avg_heart_rate_bpm=fit_hr(lap.get("avg_heart_rate")),
                    )
                    for i, lap in enumerate(selected_laps)
                ],
            )
        )
    if not batch.activities:
        raise ValueError("FIT contains no activity sessions; monitoring FIT files are unsupported.")
    if invalid_hr:
        batch.warnings.append(
            f"FIT invalid heart-rate readings excluded: {invalid_hr}; retained as missing."
        )
    return batch


def parse_file(
    raw: bytes,
    extension: str,
    *,
    settings: Settings,
    timezone: str | None = None,
    distance_unit: str | None = None,
    sport: Sport | None = None,
    synthetic: bool = False,
) -> ImportBatch:
    if len(raw) > settings.max_import_bytes:
        raise CoachError("Import exceeds configured file size limit.")
    if extension == ".csv":
        batch = parse_csv(
            raw, timezone=timezone, distance_unit=distance_unit, max_rows=settings.max_import_rows
        )
    elif extension == ".tcx":
        batch = parse_tcx(raw, max_rows=settings.max_import_rows)
    elif extension == ".gpx":
        batch = parse_gpx(raw, sport=sport, max_rows=settings.max_import_rows)
    elif extension == ".fit":
        batch = parse_fit(raw, max_rows=settings.max_import_rows)
    else:
        raise CoachError("Supported import formats are FIT, TCX, GPX and CSV.")
    if len(batch.activities) + len(batch.daily_metrics) > settings.max_import_rows:
        raise ValueError("Import record limit exceeded.")
    if synthetic:
        for item in [*batch.activities, *batch.daily_metrics]:
            item.synthetic = True
    return batch


def import_file(path: Path, db: Database, settings: Settings, **options: Any) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            raw = f.read(settings.max_import_bytes + 1)
        batch = parse_file(raw, path.suffix.lower(), settings=settings, **options)
        return db.ingest(batch, raw, path.suffix.lower().lstrip("."))
    except CoachError:
        db.record_failure("manual", "import_rejected")
        raise
    except Exception:
        db.record_failure("manual", "invalid_source")
        raise CoachError(
            "Import rejected. Check schema, explicit units, timestamps and size limits."
        ) from None
