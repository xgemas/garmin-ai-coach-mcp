from datetime import UTC, datetime, timedelta

import pytest
from defusedxml.common import DefusedXmlException
from garmin_fit_sdk import Encoder

from garmin_ai_coach.db import CoachError
from garmin_ai_coach.importers import (
    import_file,
    parse_csv,
    parse_fit,
    parse_gpx,
    parse_tcx,
    timestamp,
)


@pytest.mark.parametrize(
    "value,zone",
    [
        ("2026-10-25T02:30:00", "Europe/Copenhagen"),
        ("2026-03-29T02:30:00", "Europe/Copenhagen"),
        ("2026-11-23T10:00:00", None),
    ],
)
def test_ambiguous_or_unqualified_times_rejected(value, zone):
    with pytest.raises(ValueError):
        timestamp(value, zone)


def test_timezone_conversion():
    assert timestamp("2026-11-23T11:00:00", "Europe/Copenhagen") == datetime(
        2026, 11, 23, 10, tzinfo=UTC
    )


def test_csv_nulls_and_units():
    raw = (
        b"sport,start_time,duration_s,distance_m,avg_power_w,synthetic\n"
        b"cycling,2026-11-23T10:00:00Z,3600,,,true\n"
    )
    result = parse_csv(raw)
    assert result.activities[0].distance_m is None
    assert result.activities[0].avg_power_w is None
    assert result.activities[0].synthetic


def test_garmin_csv_requires_distance_unit():
    raw = b"Activity Type,Date,Time,Distance\nCycling,2026-11-23 11:00:00,1:00:00,30\n"
    with pytest.raises(ValueError, match="distance-unit"):
        parse_csv(raw, timezone="Europe/Copenhagen")
    activity = parse_csv(raw, timezone="Europe/Copenhagen", distance_unit="km").activities[0]
    assert activity.distance_m == 30000
    assert activity.duration_s == 3600


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1"])
def test_invalid_measurements_rejected(value):
    raw = f"day,weight_kg\n2026-11-23,{value}\n".encode()
    with pytest.raises(ValueError):
        parse_csv(raw)


def test_csv_row_limit():
    with pytest.raises(ValueError, match="limit"):
        parse_csv(b"day,weight_kg\n2026-11-23,88\n2026-11-24,88\n", max_rows=1)


TCX = b"""<?xml version="1.0"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
<Activities><Activity Sport="Running"><Id>2026-11-23T10:00:00Z</Id>
<Lap StartTime="2026-11-23T10:00:00Z"><TotalTimeSeconds>600</TotalTimeSeconds>
<DistanceMeters>2000</DistanceMeters><Track>
<Trackpoint><Time>2026-11-23T10:00:00Z</Time><HeartRateBpm><Value>130</Value></HeartRateBpm></Trackpoint>
<Trackpoint><Time>2026-11-23T10:10:00Z</Time><DistanceMeters>2000</DistanceMeters></Trackpoint>
</Track></Lap></Activity></Activities></TrainingCenterDatabase>"""


def test_tcx_laps_and_samples():
    result = parse_tcx(TCX).activities[0]
    assert result.sport == "running"
    assert result.duration_s == 600
    assert len(result.laps) == 1
    assert result.samples[0].heart_rate_bpm == 130
    assert result.samples[1].heart_rate_bpm is None


def test_xml_entities_disabled():
    with pytest.raises(DefusedXmlException):
        parse_tcx(b'<!DOCTYPE x [<!ENTITY secret SYSTEM "file:///etc/passwd">]><x>&secret;</x>')


def test_gpx_estimates_are_labelled():
    raw = b"""<gpx><trk><type>running</type><trkseg>
    <trkpt lat="55" lon="12"><time>2026-11-23T10:00:00Z</time></trkpt>
    <trkpt lat="55.01" lon="12"><time>2026-11-23T10:10:00Z</time></trkpt>
    </trkseg></trk></gpx>"""
    batch = parse_gpx(raw)
    activity = batch.activities[0]
    assert 1100 < activity.distance_m < 1120
    assert activity.distance_kind == "estimate"
    assert activity.duration_kind == "derived"
    assert activity.avg_heart_rate_bpm is None
    assert batch.warnings


def test_gpx_segment_gaps_not_added_to_distance():
    raw = b"""<gpx><trk><trkseg><trkpt lat="0" lon="0">
    <time>2026-11-23T10:00:00Z</time></trkpt></trkseg>
    <trkseg><trkpt lat="50" lon="10">
    <time>2026-11-23T11:00:00Z</time></trkpt></trkseg></trk></gpx>"""
    assert parse_gpx(raw).activities[0].distance_m == 0


def test_untimed_gpx_rejected():
    with pytest.raises(ValueError):
        parse_gpx(b'<gpx><trk><trkseg><trkpt lat="55" lon="12"/></trkseg></trk></gpx>')


def fit_bytes(*, session_timestamp_at_start=False, timer_seconds=3600):
    start = datetime(2026, 11, 23, 10, tzinfo=UTC)
    encoder = Encoder()
    encoder.write_mesg(
        {
            "mesg_num": 0,
            "type": "activity",
            "manufacturer": "development",
            "product": 0,
            "time_created": start,
        }
    )
    for seconds in (0, 10, 3600):
        encoder.write_mesg(
            {
                "mesg_num": 20,
                "timestamp": start + timedelta(seconds=seconds),
                "power": 200,
                "heart_rate": 140,
                "distance": seconds * 8,
            }
        )
    encoder.write_mesg(
        {
            "mesg_num": 19,
            "start_time": start,
            "timestamp": start + timedelta(seconds=3600),
            "total_timer_time": timer_seconds,
            "total_elapsed_time": 3600,
            "total_distance": 28800,
        }
    )
    encoder.write_mesg(
        {
            "mesg_num": 18,
            "timestamp": start if session_timestamp_at_start else start + timedelta(seconds=3600),
            "start_time": start,
            "sport": "cycling",
            "total_timer_time": timer_seconds,
            "total_elapsed_time": 3600,
            "total_distance": 28800,
            "avg_power": 200,
        }
    )
    return bytes(encoder.close())


def test_real_fit_sdk_decode():
    activity = parse_fit(fit_bytes()).activities[0]
    assert activity.sport == "cycling"
    assert activity.distance_m == 28800
    assert len(activity.samples) == 3
    assert len(activity.laps) == 1


def test_fit_session_stamped_at_start_keeps_full_trace_and_laps():
    activity = parse_fit(fit_bytes(session_timestamp_at_start=True)).activities[0]
    assert len(activity.samples) == 3
    assert activity.samples[-1].timestamp == activity.start_time + timedelta(seconds=3600)
    assert len(activity.laps) == 1


def test_fit_trace_window_uses_elapsed_time_including_pauses():
    activity = parse_fit(fit_bytes(session_timestamp_at_start=True, timer_seconds=1800)).activities[
        0
    ]
    assert activity.duration_s == 1800
    assert activity.elapsed_s == 3600
    assert len(activity.samples) == 3
    assert activity.samples[-1].timestamp == activity.start_time + timedelta(seconds=3600)


def test_corrupt_fit_rejected():
    raw = bytearray(fit_bytes())
    raw[-1] ^= 0xFF
    with pytest.raises(ValueError, match="CRC"):
        parse_fit(bytes(raw))


def test_optional_zero_header_crc_with_valid_file_crc():
    from garmin_fit_sdk.crc_calculator import CrcCalculator

    raw = bytearray(fit_bytes())
    raw[12:14] = b"\x00\x00"
    crc = CrcCalculator.calculate_crc(raw, 0, len(raw) - 2)
    raw[-2:] = crc.to_bytes(2, "little")
    assert len(parse_fit(bytes(raw)).activities) == 1


def test_optional_header_does_not_allow_bad_file_crc():
    raw = bytearray(fit_bytes())
    raw[12:14] = b"\x00\x00"
    raw[-1] ^= 0xFF
    with pytest.raises(ValueError, match="CRC"):
        parse_fit(bytes(raw))


def test_nonzero_bad_header_crc_rejected_even_with_valid_file_crc():
    from garmin_fit_sdk.crc_calculator import CrcCalculator

    raw = bytearray(fit_bytes())
    raw[12:14] = b"\x01\x00" if raw[12:14] != b"\x01\x00" else b"\x02\x00"
    raw[-2:] = CrcCalculator.calculate_crc(raw, 0, len(raw) - 2).to_bytes(2, "little")
    with pytest.raises(ValueError, match="CRC"):
        parse_fit(bytes(raw))


def test_fit_sensor_dropout_retains_missing_values():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    encoder = Encoder()
    encoder.write_mesg(
        {
            "mesg_num": 0,
            "type": "activity",
            "manufacturer": "development",
            "product": 0,
            "time_created": start,
        }
    )
    encoder.write_mesg({"mesg_num": 20, "timestamp": start, "heart_rate": 0})
    encoder.write_mesg(
        {
            "mesg_num": 18,
            "timestamp": start + timedelta(seconds=600),
            "start_time": start,
            "sport": "running",
            "total_timer_time": 600,
            "total_elapsed_time": 600,
            "avg_heart_rate": 0,
        }
    )
    result = parse_fit(bytes(encoder.close()))
    assert result.activities[0].samples[0].heart_rate_bpm is None
    assert result.activities[0].avg_heart_rate_bpm is None
    assert len(result.warnings) == 1
    assert "2" in result.warnings[0]


def test_atomic_import_with_failure_history(db, settings, tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text(
        "sport,start_time,duration_s\nrunning,2026-11-23T10:00:00Z,600\nrunning,INVALID,10\n"
    )
    with pytest.raises(CoachError):
        import_file(path, db, settings)
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM activities").fetchone()[0] == 0
        assert conn.execute("SELECT status FROM sync_history").fetchone()[0] == "failed"


def test_import_size_bounded(db, settings, tmp_path):
    path = tmp_path / "large.csv"
    path.write_bytes(b"x" * 1025)
    small = settings.model_copy(update={"max_import_bytes": 1024})
    with pytest.raises(CoachError, match="size"):
        import_file(path, db, small)
