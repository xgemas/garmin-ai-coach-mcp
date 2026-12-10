from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from garmin_ai_coach.db import CoachError
from garmin_ai_coach.providers import GarminPersonalProvider, ProviderRequest


def enabled(settings):
    return settings.model_copy(
        update={"garmin_enabled": True, "garmin_personal_api_key": SecretStr("SYNTHETIC-TEST-KEY")}
    )


def request():
    return ProviderRequest(start=date(2026, 11, 1), end=date(2026, 11, 28))


def test_provider_disabled_without_opt_in(settings):
    with pytest.raises(CoachError):
        GarminPersonalProvider(settings)


@pytest.mark.parametrize(
    "field,value",
    [
        ("weight_kg", 88000),
        ("resting_hr_bpm", 0),
        ("hrv_garmin_overnight_ms", 0),
        ("sleep_duration_s", -1),
        ("weight_kg", "invalid"),
    ],
)
def test_invalid_daily_measurements_are_missing_with_warnings(field, value):
    from garmin_ai_coach.models import ImportBatch
    from garmin_ai_coach.providers import append_daily_measurement

    batch = ImportBatch()
    append_daily_measurement(batch, "2026-06-05", field, value)
    assert batch.daily_metrics == []
    assert len(batch.warnings) == 1
    assert field in batch.warnings[0]
    assert str(value) not in batch.warnings[0] if value != "invalid" else True


def test_invalid_date_remains_a_structural_error():
    from garmin_ai_coach.models import ImportBatch
    from garmin_ai_coach.providers import append_daily_measurement

    with pytest.raises(CoachError, match="date or structure"):
        append_daily_measurement(ImportBatch(), "not-a-date", "weight_kg", 88)


@pytest.mark.parametrize(
    "field,value",
    [
        ("avg_heart_rate_bpm", 0),
        ("avg_power_w", -1),
        ("normalized_power_w", 4000),
        ("distance_m", -1),
    ],
)
def test_invalid_optional_activity_measurements_are_missing(field, value):
    from garmin_ai_coach.models import ImportBatch
    from garmin_ai_coach.providers import source_activity

    batch = ImportBatch()
    activity = source_activity(
        batch, sport="running", start_time="2026-10-07T10:00:00Z", duration_s=600, **{field: value}
    )
    assert getattr(activity, field) is None
    assert field in batch.warnings[0]


def test_invalid_required_activity_fields_still_rejected():
    from garmin_ai_coach.models import ImportBatch
    from garmin_ai_coach.providers import source_activity

    with pytest.raises(CoachError, match="duration or structure"):
        source_activity(
            ImportBatch(), sport="running", start_time="2026-10-07T10:00:00Z", duration_s=0
        )


def test_official_contract_mapping_and_no_writes(settings):
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        assert req.url.host == "personal.connectapi.garmin.com"
        if req.method == "POST":
            assert req.url.path == GarminPersonalProvider.TOKEN_PATH
            return httpx.Response(
                200, json={"access_token": "SYNTHETIC-ACCESS-TOKEN", "expires_in": 86400}
            )
        assert req.method == "GET"
        assert req.headers["Authorization"] == "Bearer SYNTHETIC-ACCESS-TOKEN"
        if "activitylist-service" in req.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "activityId": 123,
                        "activityType": {"typeKey": "cycling"},
                        "startTimeGMT": "2026-11-23 10:00:00",
                        "duration": 3600,
                        "distance": 30000,
                        "avgPower": 200,
                    }
                ],
            )
        if "dailysummaries" in req.url.path:
            return httpx.Response(
                200,
                json={"data": [{"calendarDate": "2026-11-23", "heartRate": {"restingValue": 42}}]},
            )
        if "sleep" in req.url.path:
            return httpx.Response(
                200, json=[{"calendarDate": "2026-11-23", "sleepTimeSeconds": 28000}]
            )
        if "hrv" in req.url.path:
            return httpx.Response(
                200, json={"hrvSummaries": [{"calendarDate": "2026-11-23", "lastNightAvg": 60}]}
            )
        if "weight" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "dailyWeightSummaries": [
                        {"summaryDate": "2026-11-23", "latestWeight": {"weight": 88}}
                    ]
                },
            )
        raise AssertionError("Undocumented request")

    with GarminPersonalProvider(
        enabled(settings), transport=httpx.MockTransport(handler), sleeper=lambda _: None
    ) as provider:
        result = provider.collect(request())
    assert result.batch.activities[0].distance_m == 30000
    assert result.batch.activities[0].avg_heart_rate_bpm is None
    assert result.batch.daily_metrics[-1].weight_kg == 88
    assert result.batch.daily_metrics[0].resting_hr_bpm == 42
    assert result.batch.daily_metrics[2].hrv_garmin_overnight_ms == 60
    assert b"SYNTHETIC-ACCESS-TOKEN" not in result.raw
    assert b"SYNTHETIC-TEST-KEY" not in result.raw
    assert len([c for c in calls if c[0] == "POST"]) == 1


@pytest.mark.parametrize("status", [401, 403, 429, 500, 302])
def test_provider_errors_sanitized_and_never_retried(settings, status):
    count = 0

    def handler(req):
        nonlocal count
        count += 1
        return httpx.Response(
            status, text="SYNTHETIC-SENSITIVE-BODY", headers={"Location": "https://example.com"}
        )

    with GarminPersonalProvider(
        enabled(settings), transport=httpx.MockTransport(handler), sleeper=lambda _: None
    ) as provider:
        with pytest.raises(CoachError) as exc:
            provider.collect(request())
    assert "SYNTHETIC-SENSITIVE-BODY" not in str(exc.value)
    assert "SYNTHETIC-TEST-KEY" not in str(exc.value)
    assert count == 1


def test_sync_range_bounded(settings):
    with GarminPersonalProvider(
        enabled(settings), transport=httpx.MockTransport(lambda r: None)
    ) as provider:
        with pytest.raises(CoachError, match="31"):
            provider.collect(ProviderRequest(start=date(2026, 1, 1), end=date(2026, 11, 28)))


def test_region_validation(settings):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        type(settings)(_env_file=None, garmin_region="example.org")
