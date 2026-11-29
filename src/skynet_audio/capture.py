"""Phrase state machine independent of microphone drivers and ASR weights."""

import os
import re
import wave
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .storage import utc_now, write_json

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320  # WebRTC VAD accepts 20 ms frames at 16 kHz.
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE


def tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е")))


def phrase_in(text: str, phrases: list[str]) -> str | None:
    words = tokens(text)
    for phrase in phrases:
        pattern = tokens(phrase)
        if pattern and any(
            words[i : i + len(pattern)] == pattern
            for i in range(len(words) - len(pattern) + 1)
        ):
            return phrase
    return None


class Recorder:
    def __init__(self, config, on_event=print):
        self.config = config
        self.on_event = on_event
        self.state = "waiting"
        self.buffer = deque(
            maxlen=max(1, round(config.pre_roll_seconds / FRAME_SECONDS))
        )
        self.samples = 0
        self.writer = None
        self.handle = None
        self.folder = None
        self.capture = None
        self.last_speech = 0.0
        self.closing_at = None
        self.closing_speech = 0.0
        self.completed = []

    @property
    def time(self):
        return self.samples / SAMPLE_RATE

    def feed(self, pcm: bytes, *, speech: bool, text: str = "", final=False):
        if len(pcm) != FRAME_BYTES:
            raise ValueError("Ожидается один PCM16 mono кадр 20 мс / 16 кГц")
        start = self.time
        self.samples += FRAME_SAMPLES
        self.buffer.append((start, pcm))
        if self.state == "waiting":
            greeting = phrase_in(text, self.config.start_phrases)
            if greeting:
                self.start(greeting, tentative=not final)
            return

        self.writer.writeframesraw(pcm)
        if (
            self.capture["start_trigger"].get("tentative")
            and final
            and phrase_in(text, self.config.start_phrases)
        ):
            self.capture["start_trigger"]["tentative"] = False
        if speech:
            self.last_speech = self.time
        goodbye = phrase_in(text, self.config.end_phrases) if final else None
        # Mentioning a farewell before another question must not close the visit.
        if goodbye and tokens(text)[-len(tokens(goodbye)) :] != tokens(goodbye):
            goodbye = None
        if goodbye:
            self.state = "closing"
            self.closing_at = self.time
            self.closing_speech = 0.0
            self.capture["end_trigger"] = {
                "phrase": goodbye,
                "offset_seconds": self.time - self.capture["stream_start_seconds"],
            }
        elif self.state == "closing":
            if speech:
                self.closing_speech += FRAME_SECONDS
            # A full recognized utterance after farewell cancels the boundary.
            if (final and tokens(text)) or self.closing_speech > 8.0:
                self.state = "recording"
                self.closing_at = None
        elapsed = (self.samples - self.capture["stream_start_sample"]) / SAMPLE_RATE
        if elapsed >= self.config.max_duration_seconds:
            self.finish("max_duration")
        elif (
            self.state == "closing"
            and self.time - max(self.last_speech, self.closing_at)
            >= self.config.closing_silence_seconds
        ):
            self.finish("farewell")
        elif self.time - self.last_speech >= self.config.silence_timeout_seconds:
            self.finish("silence_timeout")

    def start(self, phrase=None, *, tentative=False):
        if self.state != "waiting":
            return
        identifier = uuid4().hex
        self.folder = Path(self.config.data_dir) / "visits" / identifier
        self.folder.mkdir(parents=True)
        stream_start = self.buffer[0][0] if self.buffer else self.time
        started_at = datetime.now(UTC) - timedelta(seconds=self.time - stream_start)
        self.capture = {
            "schema": "skynet.capture.v1",
            "visit_id": identifier,
            "shift_id": self.config.shift_id,
            "status": "recording",
            "started_at": started_at.isoformat(),
            "stream_start_seconds": stream_start,
            "stream_start_sample": round(stream_start * SAMPLE_RATE),
            "device": self.config.device,
            "sample_rate": SAMPLE_RATE,
            "start_trigger": {
                "phrase": phrase,
                "tentative": tentative,
                "offset_seconds": self.time - stream_start,
            },
            "quality_flags": [],
        }
        write_json(self.folder / "capture.json", self.capture)
        self.handle = (self.folder / "audio.wav.part").open("wb")
        self.writer = wave.open(self.handle, "wb")  # noqa: SIM115 - closed by finish()
        self.state = "recording"
        self.writer.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        self.writer.writeframesraw(b"".join(frame for _, frame in self.buffer))
        self.last_speech = self.time
        self.on_event(f"Запись: {identifier}")

    def flag_gap(self, reason="audio_gap"):
        self.buffer.clear()
        if self.capture is not None and self.state != "waiting":
            self.capture["quality_flags"] = sorted(
                set(self.capture["quality_flags"]) | {reason}
            )
            write_json(self.folder / "capture.json", self.capture)

    def finish(self, reason="manual"):
        if self.state == "waiting":
            return None
        if self.writer is not None:
            try:
                self.writer.close()
                self.handle.flush()
                os.fsync(self.handle.fileno())
            finally:
                self.handle.close()
                self.writer = self.handle = None
        partial = self.folder / "audio.wav.part"
        if partial.exists():
            os.replace(partial, self.folder / "audio.wav")
        self.capture.update(
            status="ready",
            ended_at=utc_now(),
            end_reason=reason,
            duration_seconds=(self.samples - self.capture["stream_start_sample"])
            / SAMPLE_RATE,
        )
        if reason != "farewell":
            self.capture["quality_flags"] = sorted(
                set(self.capture["quality_flags"]) | {reason}
            )
        write_json(self.folder / "capture.json", self.capture)
        completed = self.folder
        self.completed.append(completed)
        self.on_event(f"Сохранено: {completed.name} ({reason})")
        self.state = "waiting"
        self.capture = None
        self.buffer.clear()
        self.closing_at = None
        return completed
