import json
import os
import subprocess
import sys
from datetime import date

import pytest

from garmin_ai_coach.cli import build_parser, run
from garmin_ai_coach.db import CoachError


def test_cli_end_to_end(tmp_path):
    data_dir = tmp_path / "local-data"
    env = {**os.environ, "COACH_DATA_DIR": str(data_dir), "COACH_GARMIN_ENABLED": "false"}
    command = [sys.executable, "-m", "garmin_ai_coach.cli"]
    initialized = subprocess.run(
        [*command, "init"], capture_output=True, text=True, env=env, timeout=15
    )
    assert initialized.returncode == 0
    assert json.loads(initialized.stdout)["status"] == "initialized"
    path = tmp_path / "synthetic.csv"
    path.write_text(
        "sport,start_time,duration_s,distance_m,synthetic\nrunning,2026-11-23T10:00:00Z,1800,5000,true\n"
    )
    first = subprocess.run(
        [*command, "import", str(path)], capture_output=True, text=True, env=env, timeout=15
    )
    second = subprocess.run(
        [*command, "import", str(path)], capture_output=True, text=True, env=env, timeout=15
    )
    assert first.returncode == second.returncode == 0
    assert json.loads(first.stdout)["imports"][0]["activities_added"] == 1
    assert json.loads(second.stdout)["imports"][0]["status"] == "duplicate"
    quality = subprocess.run(
        [*command, "status"], capture_output=True, text=True, env=env, timeout=15
    )
    assert json.loads(quality.stdout)["data"]["activities"] == 1


def test_cli_configuration_errors_do_not_echo_secrets(tmp_path):
    env = {
        **os.environ,
        "COACH_DATA_DIR": str(tmp_path),
        "COACH_GARMIN_REGION": "SYNTHETIC-SECRET-INVALID-REGION",
    }
    result = subprocess.run(
        [sys.executable, "-m", "garmin_ai_coach.cli", "status"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert result.returncode == 1
    assert "SYNTHETIC-SECRET" not in result.stdout + result.stderr
    assert json.loads(result.stdout)["error"]["code"] == "operation_failed"


def test_local_plan_storage(db, settings, tmp_path, capsys):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"id": "synthetic", "name": "Synthetic plan", "sessions": []}))
    args = build_parser().parse_args(["import-plan", str(path)])
    assert run(args, settings) == 0
    capsys.readouterr()
    with db.read() as conn:
        assert conn.execute("SELECT name FROM training_plans").fetchone()[0] == "Synthetic plan"


def test_explicit_sync_window_requires_enabled_provider(db, settings):
    args = build_parser().parse_args(["sync", "--start", "2026-01-01", "--end", "2026-03-01"])
    with pytest.raises(CoachError, match="disabled"):
        run(args, settings)


def test_failed_sync_does_not_advance_checkpoint(db, settings):
    args = build_parser().parse_args(["sync", "--start", "2026-11-01", "--end", "2026-11-02"])
    with pytest.raises(CoachError):
        run(args, settings)
    with db.read() as conn:
        assert (
            conn.execute(
                "SELECT value_json FROM athlete_settings WHERE key='sync_checkpoint'"
            ).fetchone()
            is None
        )
        assert conn.execute("SELECT status FROM sync_history").fetchone()[0] == "failed"


def test_successful_sync_checkpoint_and_overlap(db, settings, monkeypatch, capsys):
    from garmin_ai_coach.models import DailyMetric, ImportBatch
    from garmin_ai_coach.providers import ProviderResult

    requests = []

    class SyntheticOfficialProvider:
        def __init__(self, settings):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def collect(self, request):
            requests.append(request)
            return ProviderResult(
                ImportBatch(
                    daily_metrics=[DailyMetric(day="2026-11-02", resting_hr_bpm=42, synthetic=True)]
                ),
                b"synthetic official transport test; readings are fictional",
                "garmin_personal_json",
            )

    monkeypatch.setattr("garmin_ai_coach.cli.GarminPersonalProvider", SyntheticOfficialProvider)
    args = build_parser().parse_args(["sync", "--start", "2026-11-01", "--end", "2026-11-03"])
    assert run(args, settings) == 0
    capsys.readouterr()
    with db.read() as conn:
        assert (
            json.loads(
                conn.execute(
                    "SELECT value_json FROM athlete_settings WHERE key='sync_checkpoint'"
                ).fetchone()[0]
            )
            == "2026-11-03"
        )
    assert run(build_parser().parse_args(["sync", "--end", "2026-11-05"]), settings) == 0
    capsys.readouterr()
    assert requests[-1].start == date(2026, 11, 1)
