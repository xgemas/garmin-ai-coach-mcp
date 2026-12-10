"""One bounded scheduled refresh. Credentials never enter task arguments or status."""

import json
import os
import subprocess
import sys
from pathlib import Path

from .config import Settings
from .db import Database, now_iso

ROOT = Path(os.environ.get("COACH_PROJECT_DIR", Path.cwd())).resolve()


def pending_job(db: Database) -> dict | None:
    with db.read() as conn:
        row = conn.execute(
            "SELECT value_json FROM athlete_settings WHERE key='sync_job'"
        ).fetchone()
    job = json.loads(row[0]) if row else None
    return job if job and job.get("status") == "pending" else None


def refresh(settings: Settings) -> str:
    db = Database(settings.database_path)
    db.profile()  # Never initialize or migrate an unexpected database.
    job = pending_job(db)
    commands = []
    if job:
        commands.append(["sync", "--resume"] + (["--with-fit"] if job["with_fit"] else []))
    commands.append(["sync", "--with-fit"])
    for args in commands:
        result = subprocess.run(
            [sys.executable, "-m", "garmin_ai_coach.cli", *args],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25 * 60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if result.returncode:
            raise RuntimeError("sync_failed")
        if pending_job(db):
            return "pending"  # Resume additional historical windows on the next run.
    return "complete"


def main() -> int:
    os.chdir(ROOT)
    settings = None
    status = {"started_at": now_iso(), "status": "failed", "with_fit": True}
    try:
        settings = Settings()
        status["status"] = refresh(settings)
    except subprocess.TimeoutExpired:
        status["error_code"] = "sync_timeout"
    except Exception:
        status["error_code"] = "sync_failed_check_local_configuration_and_sync_history"
    status["completed_at"] = now_iso()
    directory = settings.data_dir if settings else ROOT / "data"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "auto_sync_status.json"
    temporary = target.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(status, indent=2), encoding="utf-8")
    temporary.replace(target)
    return 1 if status["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
