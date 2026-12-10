import io
import json
import zipfile
from datetime import date

import pytest

from garmin_ai_coach.db import CoachError
from garmin_ai_coach.downloads import decode_download
from garmin_ai_coach.models import ImportBatch
from garmin_ai_coach.providers import ProviderResult
from garmin_ai_coach.sync import synchronize


class FakeProvider:
    def __init__(self):
        self.requests = []
        self.fail_on = None

    def collect(self, request):
        self.requests.append(request)
        if request.start == self.fail_on:
            raise CoachError("Synthetic upstream failure.")
        raw = json.dumps([str(request.start), str(request.end)]).encode()
        return ProviderResult(ImportBatch(), raw, "test")


def test_backfill_windows_and_resume(db):
    provider = FakeProvider()
    first = synchronize(db, provider, date(2026, 1, 1), date(2026, 3, 15), max_windows=1)
    assert first["status"] == "pending"
    assert first["next_date"] == "2026-02-01"
    final = synchronize(db, provider, date(2026, 1, 1), date(2026, 3, 15), resume=True)
    assert final["status"] == "complete"
    assert [(r.start, r.end) for r in provider.requests] == [
        (date(2026, 1, 1), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 3, 3)),
        (date(2026, 3, 4), date(2026, 3, 15)),
    ]


def test_failure_keeps_last_completed_window(db):
    provider = FakeProvider()
    provider.fail_on = date(2026, 2, 1)
    with pytest.raises(CoachError):
        synchronize(db, provider, date(2026, 1, 1), date(2026, 3, 15))
    with db.read() as conn:
        checkpoint = json.loads(
            conn.execute(
                "SELECT value_json FROM athlete_settings WHERE key='sync_checkpoint'"
            ).fetchone()[0]
        )
    assert checkpoint == "2026-01-31"
    provider.fail_on = None
    assert (
        synchronize(db, provider, date(2026, 1, 1), date(2026, 3, 15), resume=True)["status"]
        == "complete"
    )


def test_pending_job_cannot_be_overwritten(db):
    provider = FakeProvider()
    synchronize(db, provider, date(2026, 1, 1), date(2026, 3, 15), max_windows=1)
    with pytest.raises(CoachError, match="unfinished"):
        synchronize(db, provider, date(2026, 2, 1), date(2026, 3, 15))


def test_original_zip_and_fit_decoding(settings):
    from test_importers import fit_bytes

    raw = fit_bytes()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("original/activity.fit", raw)
    result = decode_download(archive.getvalue(), settings)
    assert len(result.batch.activities) == 1
    assert result.raw == archive.getvalue()
    assert decode_download(raw, settings).source_format == "fit"


@pytest.mark.parametrize("name", ["../bad.fit", "/bad.fit", "C:/bad.fit", "..\\bad.fit"])
def test_archive_paths_rejected(settings, name):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(name, b"invalid")
    with pytest.raises(CoachError, match="unsafe archive"):
        decode_download(archive.getvalue(), settings)


def test_zip_expanded_limit(settings):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.fit", b"0" * 2048)
    with pytest.raises(CoachError):
        decode_download(archive.getvalue(), settings.model_copy(update={"max_import_bytes": 1024}))


def test_fit_failure_resume_skips_completed_downloads(db, ride):
    from datetime import timedelta

    first = ride.model_copy(update={"external_id": "123"})
    second = ride.model_copy(
        update={
            "external_id": "456",
            "start_time": ride.start_time + timedelta(days=1),
            "samples": [],
        }
    )

    class DownloadsProvider:
        fail = True
        calls = []

        def collect(self, request):
            return ProviderResult(ImportBatch(activities=[first, second]), b"summary", "test")

        def download_activity(self, ident):
            self.calls.append(ident)
            if ident == "456" and self.fail:
                raise CoachError("Synthetic download failure.")
            activity = first if ident == "123" else second
            return ProviderResult(ImportBatch(activities=[activity]), ident.encode(), "fit")

    provider = DownloadsProvider()
    start, end = date(2026, 11, 23), date(2026, 11, 25)
    with pytest.raises(CoachError):
        synchronize(db, provider, start, end, with_fit=True)
    with db.read() as conn:
        assert (
            conn.execute("SELECT 1 FROM athlete_settings WHERE key='sync_checkpoint'").fetchone()
            is None
        )
    provider.fail = False
    assert synchronize(db, provider, start, end, with_fit=True, resume=True)["status"] == "complete"
    assert provider.calls == ["123", "456", "456"]


def test_official_binary_download_transport(settings):
    import httpx
    from pydantic import SecretStr
    from test_importers import fit_bytes

    from garmin_ai_coach.providers import GarminPersonalProvider

    calls = []
    raw = fit_bytes()

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "SYNTHETIC-TOKEN"})
        assert request.url.path == "/download-service/files/activity/123"
        assert request.headers["Accept"] == "*/*"
        return httpx.Response(200, content=raw)

    configured = settings.model_copy(
        update={"garmin_enabled": True, "garmin_personal_api_key": SecretStr("SYNTHETIC")}
    )
    with GarminPersonalProvider(
        configured, transport=httpx.MockTransport(handler), sleeper=lambda _: None
    ) as provider:
        assert provider.download_activity("123").raw == raw
        with pytest.raises(CoachError):
            provider.download_activity("../123")
    assert len(calls) == 2
