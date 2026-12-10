"""Decode bounded original Garmin downloads without extracting archive paths."""

import io
import stat
import zipfile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .config import Settings
from .db import CoachError
from .importers import parse_fit
from .models import ImportBatch

if TYPE_CHECKING:
    from .providers import ProviderResult


def decode_download(raw: bytes, settings: Settings) -> "ProviderResult":
    from .providers import ProviderResult

    if not isinstance(raw, bytes) or not raw or len(raw) > settings.max_import_bytes:
        raise CoachError("Garmin activity download is empty or exceeds its size limit.")
    try:
        if raw[8:12] == b".FIT":
            batch = parse_fit(raw, max_rows=settings.max_import_rows)
            return ProviderResult(batch, raw, "fit")
        batch = ImportBatch()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > 100:
                raise ValueError("Archive entry limit")
            total = sum(entry.file_size for entry in entries)
            if total > settings.max_import_bytes:
                raise ValueError("Expanded size limit")
            names = set()
            for entry in entries:
                name = entry.filename.replace("\\", "/")
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or ":" in name
                    or name in names
                    or entry.flag_bits & 1
                    or stat.S_ISLNK(entry.external_attr >> 16)
                ):
                    raise ValueError("Unsafe archive entry")
                names.add(name)
                if entry.is_dir() or path.suffix.lower() != ".fit":
                    continue
                with archive.open(entry) as stream:
                    content = stream.read(settings.max_import_bytes + 1)
                if len(content) > settings.max_import_bytes:
                    raise ValueError("Expanded size limit")
                parsed = parse_fit(content, max_rows=settings.max_import_rows)
                batch.activities.extend(parsed.activities)
                batch.warnings.extend(parsed.warnings)
            if not batch.activities:
                raise ValueError("No FIT activities")
            count = sum(len(a.samples) + len(a.laps) + 1 for a in batch.activities)
            if count > settings.max_import_rows:
                raise ValueError("Combined record limit")
        return ProviderResult(batch, raw, "garmin_fit_zip")
    except Exception:
        raise CoachError("Garmin download rejected: invalid FIT data or unsafe archive.") from None
