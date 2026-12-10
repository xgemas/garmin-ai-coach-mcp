"""Resumable, bounded historical synchronization. No upstream mutations."""

import json
from contextlib import contextmanager
from datetime import date, timedelta

from .db import CoachError, Database, now_iso
from .providers import ProviderRequest


def save_setting(db: Database, key: str, value: object) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO athlete_settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "value_json=excluded.value_json,updated_at=excluded.updated_at",
            (key, json.dumps(value), now_iso()),
        )


@contextmanager
def sync_lock(db: Database):
    # An OS lock is released even if the process crashes. The file holds no credentials.
    with (db.path.parent / "sync.lock").open("a+b") as handle:
        handle.seek(0)
        handle.write(b"0")
        handle.flush()
        handle.seek(0)
        try:
            import sys

            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CoachError("Another synchronization is already running.") from None
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def synchronize(
    db: Database,
    provider,
    start: date,
    end: date,
    *,
    with_fit: bool = False,
    resume: bool = False,
    max_windows: int = 12,
) -> dict:
    if end < start or not 1 <= max_windows <= 120:
        raise CoachError("Invalid sync range or window limit (1–120).")
    with sync_lock(db):
        with db.read() as conn:
            stored = conn.execute(
                "SELECT value_json FROM athlete_settings WHERE key='sync_job'"
            ).fetchone()
        if resume:
            if not stored:
                raise CoachError("No synchronization job is available to resume.")
            job = json.loads(stored[0])
            if job["with_fit"] != with_fit:
                raise CoachError("Resume must use the original --with-fit setting.")
            start, end = date.fromisoformat(job["next_date"]), date.fromisoformat(job["end_date"])
        else:
            if stored and json.loads(stored[0])["status"] == "pending":
                raise CoachError("An unfinished synchronization exists; use --resume.")
            job = {
                "start_date": str(start),
                "end_date": str(end),
                "next_date": str(start),
                "with_fit": with_fit,
                "status": "pending",
            }
            save_setting(db, "sync_job", job)
        outcomes = []
        for _ in range(max_windows):
            if start > end:
                break
            window_end = min(end, start + timedelta(days=30))
            try:
                result = provider.collect(ProviderRequest(start=start, end=window_end))
                saved = db.ingest(result.batch, result.raw, result.source_format, "garmin_personal")
                downloads = 0
                if with_fit:
                    for activity in result.batch.activities:
                        if not activity.external_id:
                            raise CoachError("Garmin summary is missing its download ID.")
                        # Durable per-ID receipts make failed-window retries cheap and idempotent.
                        key = "fit_download:" + activity.external_id
                        with db.read() as conn:
                            exists = conn.execute(
                                "SELECT 1 FROM athlete_settings WHERE key=?", (key,)
                            ).fetchone()
                        if exists:
                            continue
                        detail = provider.download_activity(activity.external_id)
                        # Match the original file to the requested summary's session.
                        from .db import activity_id

                        expected = activity_id(activity.sport, activity.start_time)
                        if expected not in {
                            activity_id(a.sport, a.start_time) for a in detail.batch.activities
                        }:
                            raise CoachError("Downloaded FIT does not match its activity summary.")
                        db.ingest(
                            detail.batch, detail.raw, detail.source_format, "garmin_personal_fit"
                        )
                        save_setting(db, key, {"completed_at": now_iso()})
                        downloads += 1
                next_date = window_end + timedelta(days=1)
                job.update(
                    next_date=str(next_date), status="complete" if window_end == end else "pending"
                )
                # Job progress and global checkpoint advance together, after every requested file.
                with db.write() as conn:
                    conn.execute(
                        "UPDATE athlete_settings SET value_json=?,updated_at=? "
                        "WHERE key='sync_job'",
                        (json.dumps(job), now_iso()),
                    )
                    conn.execute(
                        "INSERT INTO athlete_settings VALUES ('sync_checkpoint',?,?) "
                        "ON CONFLICT(key) DO UPDATE SET "
                        "value_json=max(value_json,excluded.value_json),"
                        "updated_at=excluded.updated_at",
                        (json.dumps(str(window_end)), now_iso()),
                    )
                outcomes.append(
                    {
                        **saved,
                        "start_date": str(start),
                        "end_date": str(window_end),
                        "fit_downloads": downloads,
                    }
                )
                start = next_date
            except Exception:
                db.record_failure("garmin_personal", "sync_failed")
                raise
        return {
            "status": job["status"],
            "windows": outcomes,
            "end_date": str(end),
            "next_date": job["next_date"],
            "more_windows_remaining": job["status"] != "complete",
        }
