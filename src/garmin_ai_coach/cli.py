"""Local administration/import CLI. No upstream writes or cloud deployment commands."""

import argparse
import json
import logging
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .db import CoachError, Database
from .importers import import_file
from .logging_setup import configure_logging
from .models import AthleteProfile
from .providers import GarminPersonalProvider
from .service import CoachService


def emit(result: Any) -> None:
    print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Initialize/migrate the local database")
    init.add_argument("--profile", type=Path)
    profile = sub.add_parser("profile", help="Set athlete configuration from local JSON")
    profile.add_argument("file", type=Path)
    ingest = sub.add_parser("import", help="Import local FIT, TCX, GPX or CSV files")
    ingest.add_argument("files", nargs="+", type=Path)
    ingest.add_argument("--timezone", help="Timezone for unqualified CSV wall times")
    ingest.add_argument("--distance-unit", choices=("m", "km", "mi"))
    ingest.add_argument("--sport", choices=("running", "cycling", "swimming", "other"))
    ingest.add_argument(
        "--synthetic", action="store_true", help="Label every imported record synthetic"
    )
    sub.add_parser("status", help="Read data-quality and synchronization status")
    summary = sub.add_parser("summary", help="Read weekly training summary")
    summary.add_argument("--days", type=int, default=28)
    summary.add_argument("--as-of")
    sync = sub.add_parser("sync", help="Opt-in documented Garmin Personal API pull")
    sync.add_argument("--start", type=date.fromisoformat)
    sync.add_argument("--end", type=date.fromisoformat)
    sync.add_argument("--with-fit", action="store_true")
    sync.add_argument("--resume", action="store_true")
    sync.add_argument("--max-windows", type=int, default=12)
    plan = sub.add_parser("import-plan", help="Store a local JSON plan; never upload to Garmin")
    plan.add_argument("file", type=Path)
    return parser


def run(args: argparse.Namespace, settings: Settings) -> int:
    db = Database(settings.database_path)
    service = CoachService(settings)
    if args.command == "init":
        # Validate before any settings write.
        profile = (
            AthleteProfile.model_validate_json(args.profile.read_text(encoding="utf-8"))
            if args.profile
            else None
        )
        db.initialize()
        if profile:
            db.set_profile(profile)
        else:
            with db.read() as conn:
                existing_profile = conn.execute(
                    "SELECT 1 FROM athlete_settings WHERE key='profile'"
                ).fetchone()
            if not existing_profile:
                db.set_profile(AthleteProfile(timezone=settings.timezone))
        emit({"status": "initialized", "schema_version": 1})
    elif args.command == "profile":
        profile = AthleteProfile.model_validate_json(args.file.read_text(encoding="utf-8"))
        db.set_profile(profile)
        emit({"status": "profile_updated"})
    elif args.command == "import":
        failed = False
        results = []
        for path in args.files:
            try:
                results.append(
                    import_file(
                        path,
                        db,
                        settings,
                        timezone=args.timezone,
                        distance_unit=args.distance_unit,
                        sport=args.sport,
                        synthetic=args.synthetic,
                    )
                )
                logging.getLogger("garmin_ai_coach").info("import_completed")
            except CoachError as exc:
                results.append({"status": "failed", "message": str(exc)})
                failed = True
        emit({"imports": results, "transaction_scope": "one file; each file is atomic"})
        return 1 if failed else 0
    elif args.command == "status":
        emit(service.get_data_quality_status())
    elif args.command == "summary":
        emit(service.get_training_summary(args.days, args.as_of))
    elif args.command == "sync":
        from datetime import datetime

        today = datetime.now(ZoneInfo(settings.timezone)).date()
        requested_end = args.end or today
        end = requested_end
        if end > today:
            raise CoachError("Cannot advance a synchronization checkpoint beyond today's date.")
        start = args.start
        if start is None:
            with db.read() as conn:
                checkpoint = conn.execute(
                    "SELECT value_json FROM athlete_settings WHERE key='sync_checkpoint'"
                ).fetchone()
            start = (
                date.fromisoformat(json.loads(checkpoint[0])) - timedelta(days=2)
                if checkpoint
                else end - timedelta(days=27)
            )
        if end < start:
            raise CoachError("Synchronization end date must not precede start date.")
        from .sync import synchronize

        if args.resume and (args.start or args.end):
            raise CoachError("Use --resume without new start/end dates.")
        try:
            provider = GarminPersonalProvider(settings)
        except Exception:
            db.record_failure("garmin_personal", "sync_failed")
            raise
        with provider:
            emit(
                synchronize(
                    db,
                    provider,
                    start,
                    end,
                    with_fit=args.with_fit,
                    resume=args.resume,
                    max_windows=args.max_windows,
                )
            )
    elif args.command == "import-plan":
        from .db import now_iso

        with args.file.open("rb") as file:
            raw = file.read(settings.max_import_bytes + 1)
        if len(raw) > settings.max_import_bytes:
            raise CoachError("Plan file exceeds the import size limit.")
        plan = json.loads(raw)
        allowed = {"id", "name", "starts_on", "ends_on", "sessions"}
        if (
            not isinstance(plan, dict)
            or set(plan) - allowed
            or not all(
                isinstance(plan.get(key), str) and 1 <= len(plan[key]) <= 200
                for key in ("id", "name")
            )
            or not isinstance(plan.get("sessions"), list)
        ):
            raise CoachError("Invalid local plan. Required keys: id, name, sessions.")
        for key in ("starts_on", "ends_on"):
            if plan.get(key):
                date.fromisoformat(plan[key])
        with db.write() as conn:
            conn.execute(
                "INSERT INTO training_plans VALUES (?,?,?,?,?,?) ON CONFLICT(id) "
                "DO UPDATE SET name=excluded.name,starts_on=excluded.starts_on,"
                "ends_on=excluded.ends_on,payload_json=excluded.payload_json,"
                "updated_at=excluded.updated_at",
                (
                    plan["id"],
                    plan["name"],
                    plan.get("starts_on"),
                    plan.get("ends_on"),
                    json.dumps(plan, allow_nan=False),
                    now_iso(),
                ),
            )
        emit({"status": "local_plan_stored", "upstream_modified": False})
    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        settings = Settings(**({"data_dir": args.data_dir} if args.data_dir else {}))
        configure_logging(settings.log_level)
        code = run(args, settings)
    except CoachError as exc:
        emit({"error": {"code": "operation_rejected", "message": str(exc)}})
        code = 1
    except Exception:
        # No exception text, validation inputs, token bodies or filesystem paths in output.
        emit(
            {
                "error": {
                    "code": "operation_failed",
                    "message": "Operation failed. Check local configuration and input format.",
                }
            }
        )
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
