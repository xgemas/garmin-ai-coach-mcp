import subprocess
from types import SimpleNamespace

import pytest

from garmin_ai_coach.autosync import refresh
from garmin_ai_coach.sync import save_setting


def test_refresh_uses_incremental_cli_without_secrets(db, settings, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["stdout"] == subprocess.DEVNULL
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 1500
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("garmin_ai_coach.autosync.subprocess.run", run)
    assert refresh(settings) == "complete"
    assert calls[0][-2:] == ["sync", "--with-fit"]


def test_refresh_resumes_original_job_before_incremental_sync(db, settings, monkeypatch):
    save_setting(db, "sync_job", {"status": "pending", "with_fit": False})
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        save_setting(db, "sync_job", {"status": "complete", "with_fit": False})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("garmin_ai_coach.autosync.subprocess.run", run)
    assert refresh(settings) == "complete"
    assert calls[0][-2:] == ["sync", "--resume"]
    assert calls[1][-2:] == ["sync", "--with-fit"]


def test_refresh_stops_after_failed_resume(db, settings, monkeypatch):
    save_setting(db, "sync_job", {"status": "pending", "with_fit": True})
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr("garmin_ai_coach.autosync.subprocess.run", run)
    with pytest.raises(RuntimeError, match="sync_failed"):
        refresh(settings)
    assert len(calls) == 1
    assert calls[0][-3:] == ["sync", "--resume", "--with-fit"]
