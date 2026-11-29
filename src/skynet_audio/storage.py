"""Atomic visit metadata and process locks; recordings never enter Git."""

import json
import os
import struct
import tempfile
import time
import wave
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False, indent=2, allow_nan=False)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        # Windows readers/antivirus can briefly deny replacement on a Docker bind mount.
        for attempt in range(20):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def process_lock(path: Path):
    """OS releases the advisory lock on crash; a stale file is harmless."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError(f"Процесс уже запущен: {path.name}") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError(f"Процесс уже запущен: {path.name}") from None
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def recover_recordings(root: Path) -> int:
    """Recover our fixed 44-byte PCM WAV header after an interrupted writer."""
    recovered = 0
    for folder in sorted((root / "visits").glob("*")):
        metadata = folder / "capture.json"
        if not metadata.is_file():
            continue
        capture = read_json(metadata)
        if capture.get("status") != "recording":
            continue
        partial, ready = folder / "audio.wav.part", folder / "audio.wav"
        if partial.exists() and partial.stat().st_size >= 44:
            with partial.open("r+b") as target:
                header = target.read(44)
                if header[:4] != b"RIFF" or header[36:40] != b"data":
                    raise ValueError(
                        f"Неизвестный формат незавершённого WAV: {partial}"
                    )
                size = ((partial.stat().st_size - 44) // 2) * 2
                target.truncate(44 + size)
                target.seek(4)
                target.write(struct.pack("<I", 36 + size))
                target.seek(40)
                target.write(struct.pack("<I", size))
                target.flush()
                os.fsync(target.fileno())
            os.replace(partial, ready)
        if ready.exists():
            with wave.open(str(ready), "rb") as audio:
                capture["duration_seconds"] = audio.getnframes() / audio.getframerate()
            capture.update(status="ready", end_reason="interrupted", ended_at=utc_now())
        else:
            capture.update(status="capture_failed", end_reason="interrupted")
        capture["quality_flags"] = sorted(
            set(capture.get("quality_flags", [])) | {"interrupted"}
        )
        write_json(metadata, capture)
        recovered += 1
    return recovered
