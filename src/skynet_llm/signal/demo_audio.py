"""Synthetic teaching signal; this is NOT speech recognition."""

from __future__ import annotations

import io
import struct
import wave
from hashlib import sha256
from typing import Literal

from skynet_llm.contracts import Transcript
from skynet_llm.viewer import load_examples

from .dto import SourceCoverage
from .import_sources import ImportSourceError, TranscriptionResult

DEMO_EXAMPLE_ID = "long_dialog_100"


def make_demo_wav() -> bytes:
    """One second of a deterministic square-wave marker, not recorded speech."""
    output = io.BytesIO()
    frames = b"".join(
        struct.pack("<h", 1200 if (index // 10) % 2 else -1200) for index in range(8000)
    )
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(frames)
    return output.getvalue()


class TeachingTranscriptionAdapter:
    def transcribe(
        self, data: bytes, *, media_format: Literal["wav", "mp3"]
    ) -> TranscriptionResult:
        if (
            media_format != "wav"
            or sha256(data).digest() != sha256(make_demo_wav()).digest()
        ):
            raise ImportSourceError(
                422,
                "transcription_provider_unavailable",
                "Для произвольного аудио нужен настроенный провайдер транскрибации.",
            )
        example = next(
            item for item in load_examples() if item["id"] == DEMO_EXAMPLE_ID
        )
        return TranscriptionResult(
            transcript=Transcript.model_validate(
                example["payload"]["result"]["transcript"]
            ),
            source_coverage=SourceCoverage(example["payload"]["source_coverage"]),
            model_id="signal-synthetic-audio-lookup-v1",
            synthetic=True,
        )
