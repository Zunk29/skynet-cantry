"""Local Windows bridge control, never shell commands from HTTP input."""

import os
import time
from pathlib import Path

from skynet_audio.storage import read_json, write_json

from . import dto
from .errors import AppError


def root():
    return Path(os.getenv("AUDIO_DATA_DIR", ".local/audio"))


def status(*, manager_session_ids=None):
    path = root() / "microphone-status.json"
    value = read_json(path) if path.exists() else {}
    if time.time() - value.get("heartbeat", 0) > 5:
        return dto.MicrophoneStatus(state="offline")
    result = dto.MicrophoneStatus(
        state=value["state"],
        session_id=value.get("session_id"),
        error=value.get("error"),
    )
    if manager_session_ids is not None:
        if result.session_id and result.session_id not in manager_session_ids:
            result.state = "idle"
            result.session_id = None
            result.error = None
        visits = sorted(
            (root() / "visits").glob("*/capture.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in visits:
            capture = read_json(path)
            if capture.get("shift_id") not in manager_session_ids:
                continue
            job_path = path.parent / "job.json"
            job = read_json(job_path) if job_path.exists() else {}
            result.last_visit_id = path.parent.name
            result.processing_state = job.get(
                "status",
                "recording" if capture.get("status") == "recording" else "queued",
            )
            break
    return result


def start(session, manager):
    current = status()
    if current.state == "offline":
        raise AppError(
            503,
            dto.ErrorCode.SOURCE_UNAVAILABLE,
            "Служба микрофона не запущена на компьютере",
        )
    if (
        current.session_id
        and current.session_id != session.id
        and current.state != "idle"
    ):
        raise AppError(409, dto.ErrorCode.CONFLICT, "Микрофон уже занят другой сменой")
    write_json(
        root() / "microphone-request.json",
        {"session_id": session.id, "manager_external_id": manager.external_id},
    )


def stop(session_id):
    if status().session_id == session_id:
        write_json(root() / "microphone-request.json", {"session_id": None})
