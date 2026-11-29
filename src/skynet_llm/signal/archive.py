"""Bounded ZIP batches: never extract files or use reference outcomes as inputs."""

import io
import json
import zipfile
from hashlib import sha256
from pathlib import PurePosixPath

from .import_sources import ImportSourceError, parse_upload

MAX_ENTRY_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024


def unpack_visits(data, occurred_at, *, mode="text", transcriber=None):
    if mode not in {"text", "audio"}:
        raise ImportSourceError(
            422, "invalid_archive_mode", "Выберите текст или аудио в архиве"
        )
    suffixes = {".txt"} if mode == "text" else {".wav", ".mp3"}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 500
                or sum(f.file_size for f in entries) > MAX_EXPANDED_BYTES
            ):
                raise ImportSourceError(
                    413, "archive_too_large", "Архив превышает допустимый размер"
                )
            files = [
                f
                for f in entries
                if not f.is_dir()
                and PurePosixPath(f.filename).suffix.lower() in suffixes
            ]
            if not files or len(files) > 50:
                raise ValueError
            if any(f.file_size > MAX_ENTRY_BYTES for f in files):
                raise ImportSourceError(
                    413, "archive_too_large", "Файл в архиве превышает 64 МиБ"
                )
            if any(f.flag_bits & 1 for f in files):
                raise ValueError
            visits = []
            for info in sorted(files, key=lambda f: f.filename):
                parsed = parse_upload(
                    info.filename,
                    archive.read(info),
                    occurred_at,
                    transcriber,
                    max_bytes=MAX_ENTRY_BYTES,
                )
                if parsed.errors or len(parsed.segments) != 1:
                    raise ValueError
                segment = parsed.segments[0]
                visits.append(
                    {
                        "segmentKey": info.filename,
                        "occurredAt": segment.occurred_at.isoformat(),
                        "replies": segment.normalized_transcript.model_dump(
                            mode="json"
                        )["replies"],
                        "sourceCoverage": "unknown",
                    }
                )
            return json.dumps(
                {"sourceId": "zip:" + sha256(data).hexdigest(), "visits": visits},
                ensure_ascii=False,
            ).encode()
    except ImportSourceError:
        raise
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        raise ImportSourceError(
            422,
            "invalid_archive",
            "Нужен ZIP с 1–50 TXT или WAV/MP3, до 256 МБ после распаковки. Укажите время визитов внутри смены.",
        ) from None
