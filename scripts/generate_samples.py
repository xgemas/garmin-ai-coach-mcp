"""Create small, deterministic, wholly synthetic examples; never reads athlete data."""

import csv
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

from garmin_fit_sdk import Encoder

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "sample_data"


def main() -> None:
    OUTPUT.mkdir(exist_ok=True)
    start = date(2026, 10, 19)
    schedule = {
        0: [("running", 2400, 8000, 145, None, None)],
        1: [("cycling", 3600, 30000, 135, 185, 195), ("swimming", 2700, 1800, None, None, None)],
        2: [("cycling", 5400, 45000, 155, 210, 225)],
        3: [("running", 3300, 11000, 156, None, None)],
        5: [("cycling", 7200, 60000, 140, 200, 205), ("running", 1200, 4000, 150, None, None)],
        6: [("swimming", 3600, 2500, None, None, None)],
    }
    headers = [
        "external_id",
        "sport",
        "start_time",
        "duration_s",
        "distance_m",
        "avg_heart_rate_bpm",
        "avg_power_w",
        "normalized_power_w",
        "synthetic",
    ]
    with (OUTPUT / "synthetic_activities.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for n in range(42):
            day = start + timedelta(days=n)
            for index, (sport, seconds, distance, hr, power, npower) in enumerate(
                schedule.get(day.weekday(), [])
            ):
                at = datetime.combine(day, datetime.min.time(), UTC) + timedelta(
                    hours=10 + index * 3
                )
                writer.writerow(
                    [
                        f"SYNTHETIC-{n}-{index}",
                        sport,
                        at.isoformat(),
                        seconds,
                        distance,
                        hr,
                        power,
                        npower,
                        "true",
                    ]
                )
    with (OUTPUT / "synthetic_daily_metrics.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["day", "hrv_rmssd_ms", "resting_hr_bpm", "sleep_duration_s", "weight_kg", "synthetic"]
        )
        for n in range(42):
            day = start + timedelta(days=n)
            writer.writerow(
                [
                    str(day),
                    62 + n % 5 if n < 39 else 49,
                    42 + n % 2 if n < 39 else 47,
                    28000 + n % 3 * 600 if n < 39 else 23000,
                    88 - n * 0.01,
                    "true",
                ]
            )
    # The following FIT enriches an existing CSV ride; importing both demonstrates deduplication.
    at = datetime(2026, 11, 28, 10, tzinfo=UTC)
    encoder = Encoder()
    encoder.write_mesg(
        {
            "mesg_num": 0,
            "type": "activity",
            "manufacturer": "development",
            "product": 0,
            "time_created": at,
        }
    )
    for seconds in range(0, 7201, 10):
        encoder.write_mesg(
            {
                "mesg_num": 20,
                "timestamp": at + timedelta(seconds=seconds),
                "power": 200,
                "heart_rate": 140 if seconds < 3600 else 147,
                "distance": seconds / 7200 * 60000,
                "cadence": 85,
            }
        )
    encoder.write_mesg(
        {
            "mesg_num": 19,
            "timestamp": at + timedelta(seconds=7200),
            "start_time": at,
            "total_timer_time": 7200,
            "total_elapsed_time": 7200,
            "total_distance": 60000,
        }
    )
    encoder.write_mesg(
        {
            "mesg_num": 18,
            "timestamp": at + timedelta(seconds=7200),
            "start_time": at,
            "sport": "cycling",
            "total_timer_time": 7200,
            "total_elapsed_time": 7200,
            "total_distance": 60000,
            "avg_power": 200,
            "normalized_power": 205,
            "avg_heart_rate": 140,
        }
    )
    (OUTPUT / "synthetic_steady_ride.fit").write_bytes(bytes(encoder.close()))
    tcx = Element(
        "TrainingCenterDatabase", xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"
    )
    activity = SubElement(SubElement(tcx, "Activities"), "Activity", Sport="Running")
    at = datetime(2026, 11, 26, 10, tzinfo=UTC)
    SubElement(activity, "Id").text = at.isoformat()
    lap = SubElement(activity, "Lap", StartTime=at.isoformat())
    SubElement(lap, "TotalTimeSeconds").text = "3300"
    SubElement(lap, "DistanceMeters").text = "11000"
    track = SubElement(lap, "Track")
    for seconds in range(0, 3301, 10):
        point = SubElement(track, "Trackpoint")
        SubElement(point, "Time").text = (at + timedelta(seconds=seconds)).isoformat()
        SubElement(point, "DistanceMeters").text = str(seconds / 3300 * 11000)
        SubElement(SubElement(point, "HeartRateBpm"), "Value").text = str(148 + seconds // 600)
    (OUTPUT / "synthetic_run.tcx").write_bytes(
        tostring(tcx, encoding="utf-8", xml_declaration=True)
    )
    gpx = Element(
        "gpx",
        version="1.1",
        creator="SYNTHETIC Garmin AI Coach fixture",
        xmlns="http://www.topografix.com/GPX/1/1",
    )
    track = SubElement(gpx, "trk")
    SubElement(track, "type").text = "running"
    segment = SubElement(track, "trkseg")
    at = datetime(2026, 11, 27, 10, tzinfo=UTC)
    for seconds in range(0, 1801, 60):
        point = SubElement(segment, "trkpt", lat=str(seconds / 1800 * 0.04), lon="0")
        SubElement(point, "time").text = (at + timedelta(seconds=seconds)).isoformat()
    (OUTPUT / "synthetic_track.gpx").write_bytes(
        tostring(gpx, encoding="utf-8", xml_declaration=True)
    )
    print("Created five synthetic files. Import FIT/TCX/GPX with --synthetic.")


if __name__ == "__main__":
    main()
