"""Documented, read-only provider boundary. No Garmin Connect web scraping."""

import json
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import httpx
import truststore
from pydantic import ValidationError

from .config import Settings
from .db import CoachError
from .importers import parse_file, timestamp
from .models import Activity, DailyMetric, ImportBatch, sport_name


@dataclass(frozen=True)
class ProviderRequest:
    file_path: Path | None = None
    start: date | None = None
    end: date | None = None


@dataclass(frozen=True)
class ProviderResult:
    batch: ImportBatch
    raw: bytes
    source_format: str


class Provider(Protocol):
    name: str

    def collect(self, request: ProviderRequest) -> ProviderResult:
        """Retrieve completed records; never modify the upstream account."""
        ...


def response_records(value: Any, key: str | None = None) -> list[dict]:
    if value is None:
        return []
    if key is not None:
        if not isinstance(value, dict) or key not in value:
            raise CoachError("Garmin response schema changed; no partial sync was committed.")
        value = value[key]
    if not isinstance(value, list) or not all(isinstance(record, dict) for record in value):
        raise CoachError("Garmin response schema changed; no partial sync was committed.")
    return value


def append_daily_measurement(batch: ImportBatch, day: str, field: str, value: Any) -> None:
    """Reject invalid optional measurements without guessing units or losing other series."""
    try:
        record = DailyMetric(day=day, **{field: value})
    except ValidationError as error:
        errors = error.errors(include_input=False)
        if not errors or any(item["loc"] != (field,) for item in errors):
            raise CoachError("Garmin daily record has an invalid date or structure.") from None
        batch.warnings.append(
            f"Garmin {field} measurement excluded: outside canonical bounds or invalid; "
            "original retained in raw source. Verify source units before conversion."
        )
        return
    batch.daily_metrics.append(record)


def source_activity(batch: ImportBatch, **values: Any) -> Activity:
    """Keep optional invalid summary measurements missing, with source-quality warnings."""
    try:
        return Activity(**values)
    except ValidationError as error:
        optional = {
            "avg_heart_rate_bpm",
            "avg_power_w",
            "normalized_power_w",
            "distance_m",
            "training_load",
        }
        errors = error.errors(include_input=False)
        if any(len(item["loc"]) != 1 or item["loc"][0] not in optional for item in errors):
            raise CoachError(
                "Garmin activity has an invalid timestamp, duration or structure."
            ) from None
        for field in sorted({item["loc"][0] for item in errors}):
            values[field] = None
            if field == "training_load":
                values["training_load_method"] = None
            batch.warnings.append(
                f"Garmin activity {field} measurement excluded: invalid canonical value; "
                "original retained in raw source."
            )
        try:
            return Activity(**values)
        except ValidationError:
            raise CoachError("Garmin activity has inconsistent required fields.") from None


class ManualProvider:
    name = "manual"

    def __init__(self, settings: Settings):
        self.settings = settings

    def collect(self, request: ProviderRequest) -> ProviderResult:
        if request.file_path is None:
            raise CoachError("Manual imports require a local file.")
        with request.file_path.open("rb") as f:
            raw = f.read(self.settings.max_import_bytes + 1)
        extension = request.file_path.suffix.lower()
        return ProviderResult(
            parse_file(raw, extension, settings=self.settings), raw, extension[1:]
        )


class GarminPersonalProvider:
    """Official Personal API, contract checked 2026-11-28 (Swagger v1.0.0).

    Self-only personal use. No undocumented quota or scope is assumed. All paths below
    appear in Garmin's Personal API Swagger documentation. Authentication is the only POST.
    """

    name = "garmin_personal"
    TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
    ACTIVITY_PATH = "/activitylist-service/activities/search/activities"
    MAX_PAGES = 50
    PAGE_SIZE = 99

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if not settings.garmin_enabled or not settings.garmin_personal_api_key:
            raise CoachError("Official Garmin connectivity is disabled or missing a local API key.")
        self.settings = settings
        self._key = settings.garmin_personal_api_key
        self._token: str | None = None
        self._expires = 0.0
        self._last_request = 0.0
        self._sleep = sleeper
        self._client = httpx.Client(
            base_url=f"https://personal.connectapi.garmin.{settings.garmin_region}",
            transport=transport,
            timeout=30,
            follow_redirects=False,
            trust_env=False,
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        )

    def close(self) -> None:
        self._token = None
        self._client.close()

    def __enter__(self) -> "GarminPersonalProvider":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        binary: bool = False,
    ) -> Any:
        wait = self.settings.garmin_request_interval_seconds - (
            time.monotonic() - self._last_request
        )
        if wait > 0:
            self._sleep(wait)
        self._last_request = time.monotonic()
        try:
            with self._client.stream(method, path, headers=headers, params=params) as response:
                if response.status_code == 429:
                    raise CoachError(
                        "Garmin rate limit reached. Sync stopped; retry later locally."
                    )
                if response.status_code in (401, 403):
                    raise CoachError(
                        "Garmin authorization denied. Check access locally; no automatic retry."
                    )
                if response.status_code == 204:
                    return None
                if response.status_code != 200:
                    raise CoachError(
                        f"Garmin request failed (HTTP {response.status_code}); sync paused. "
                        "Completed imports are preserved."
                    )
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > self.settings.max_import_bytes:
                        raise CoachError("Garmin response exceeded the configured size limit.")
                return bytes(raw) if binary else json.loads(raw)
        except (httpx.HTTPError, ValueError):
            raise CoachError(
                "Garmin network or response validation failed; sensitive details withheld."
            ) from None

    def _authenticate(self) -> None:
        if self._token and time.monotonic() < self._expires:
            return
        response = self._request(
            "POST",
            self.TOKEN_PATH,
            headers={
                "Authorization": "ApiKey " + self._key.get_secret_value(),
                "Accept": "*/*",
            },
            binary=True,
        )
        if isinstance(response, bytes):
            try:
                response = json.loads(response)
            except ValueError:
                import base64

                try:
                    token = response.decode("ascii").strip()
                    payload = token.split(".")[1]
                    claims = json.loads(
                        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
                    )
                    response = {
                        "access_token": token,
                        "expires_in": float(claims["exp"]) - time.time(),
                    }
                except Exception:
                    raise CoachError("Garmin returned an invalid token response.") from None
        if not isinstance(response, dict) or not isinstance(response.get("access_token"), str):
            raise CoachError("Garmin token response did not match the documented contract.")
        self._token = response["access_token"]
        # FAQ: at most 24 hours; no refresh tokens. Respect a shorter returned expiration.
        ttl = min(86400, float(response.get("expires_in", 86400)))
        self._expires = time.monotonic() + max(0, ttl - 60)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self._authenticate()
        return self._request(
            "GET",
            path,
            headers={"Authorization": "Bearer " + self._token, "Accept": "application/json"},
            params=params,
        )

    def collect(self, request: ProviderRequest) -> ProviderResult:
        if request.start is None or request.end is None:
            raise CoachError("Official sync requires an explicit date range.")
        start, end = request.start, request.end
        if not 0 <= (end - start).days <= 30:
            raise CoachError("Sync one inclusive window of at most 31 days at a time.")
        raw: dict[str, Any] = {"provider": self.name, "start": str(start), "end": str(end)}
        summaries: list[dict] = []
        for page in range(self.MAX_PAGES):
            response = self._get(
                self.ACTIVITY_PATH,
                {
                    "start": page * self.PAGE_SIZE,
                    "limit": self.PAGE_SIZE,
                    "startDate": str(start),
                    "endDate": str(end),
                    "sortOrder": "asc",
                    "excludeChildren": "false",
                },
            )
            if not isinstance(response, list) or not all(isinstance(x, dict) for x in response):
                raise CoachError(
                    "Garmin activity response schema changed; manual import remains available."
                )
            summaries.extend(response)
            if len(summaries) > self.settings.max_import_rows:
                raise CoachError(
                    "Garmin activity record limit exceeded. Use a smaller date window."
                )
            if len(response) < self.PAGE_SIZE:
                break
        else:
            raise CoachError("Garmin pagination limit reached; use a smaller date window.")
        raw["activities"] = summaries
        batch = ImportBatch(
            warnings=[
                "Official sync imports activity summaries only; "
                "import original FIT files for laps and samples.",
                "Garmin overnight HRV and manual RMSSD are separate baseline series.",
                "Garmin resting heart rate may fall back to the day's minimum, "
                "per its API contract.",
            ]
        )
        for record in summaries:
            # Multisport parent summaries would double-count their included child legs.
            if record.get("isParent"):
                continue
            start_time = timestamp(record["startTimeGMT"], "UTC")
            load = record.get("trainingStressScore")
            batch.activities.append(
                source_activity(
                    batch,
                    external_id=str(record["activityId"]),
                    sport=sport_name(record["activityType"]["typeKey"]),
                    start_time=start_time,
                    original_timezone=self.settings.timezone,
                    duration_s=record["duration"],
                    elapsed_s=record.get("elapsedDuration"),
                    distance_m=record.get("distance"),
                    avg_heart_rate_bpm=record.get("averageHR"),
                    avg_power_w=record.get("avgPower"),
                    normalized_power_w=record.get("normPower"),
                    training_load=load,
                    training_load_method="reported_tss" if load is not None else None,
                )
            )
        raw["daily"] = self._get(
            "/usersummary-service/v2/dailysummaries", {"startDate": str(start), "endDate": str(end)}
        )
        raw["sleep"] = self._get(
            "/sleep-service/sleep/dailySleepSummariesByDate",
            {"startDate": str(start), "endDate": str(end)},
        )
        raw["hrv"] = self._get(f"/hrv-service/hrv/daily/{start}/{end}")
        raw["weight"] = self._get(f"/weight-service/weight/range/{start}/{end}")
        # Strict structure checks prevent an API change looking like successful empty data.
        daily_data = raw["daily"]
        sleep_data = raw["sleep"]
        weight_data = raw["weight"]
        if daily_data is not None and not isinstance(daily_data, dict):
            raise CoachError("Garmin daily summary schema changed.")
        if sleep_data is not None and not isinstance(sleep_data, list):
            raise CoachError("Garmin sleep schema changed.")
        if weight_data is not None and not isinstance(weight_data, dict):
            raise CoachError("Garmin weight schema changed.")
        for r in response_records(daily_data, "data"):
            value = (r.get("heartRate") or {}).get("restingValue")
            if value is not None:
                append_daily_measurement(batch, r["calendarDate"], "resting_hr_bpm", value)
        for r in response_records(sleep_data):
            if r.get("sleepTimeSeconds") is not None:
                append_daily_measurement(
                    batch, r["calendarDate"], "sleep_duration_s", r["sleepTimeSeconds"]
                )
        hrv_data = raw["hrv"]
        if hrv_data is not None and not isinstance(hrv_data, dict):
            raise CoachError("Garmin HRV schema changed.")
        for r in response_records(hrv_data, "hrvSummaries"):
            if r.get("lastNightAvg") is not None:
                append_daily_measurement(
                    batch, r["calendarDate"], "hrv_garmin_overnight_ms", r["lastNightAvg"]
                )
        for r in response_records(weight_data, "dailyWeightSummaries"):
            weight = (r.get("latestWeight") or {}).get("weight")
            if weight is not None:
                append_daily_measurement(batch, r["summaryDate"], "weight_kg", weight)
        encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if len(encoded) > self.settings.max_import_bytes:
            raise CoachError("Combined Garmin response exceeds the configured source size limit.")
        return ProviderResult(batch, encoded, "garmin_personal_json")

    def download_activity(self, activity_id: str) -> ProviderResult:
        """Download original FIT data through Garmin's documented file endpoint."""
        if not activity_id.isascii() or not activity_id.isdecimal() or len(activity_id) > 20:
            raise CoachError("Activity ID must contain at most 20 ASCII digits.")
        self._authenticate()
        raw = self._request(
            "GET",
            f"/download-service/files/activity/{activity_id}",
            binary=True,
            headers={
                "Authorization": "Bearer " + self._token,
                "Accept": "*/*",
            },
        )
        from .downloads import decode_download

        return decode_download(raw, self.settings)
