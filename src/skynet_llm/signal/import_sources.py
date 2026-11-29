"""Untrusted upload parsing, without persistence, authorization or inference."""

from __future__ import annotations

import io
import json
import re
import struct
import wave
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from skynet_llm.agent import parse_consultation
from skynet_llm.contracts import Reply, Transcript

from .dto import (
    Category,
    ClientType,
    ImportSegmentError,
    Outcome,
    SourceCoverage,
)

MediaFormat = Literal["txt", "json", "wav", "mp3"]
DEFAULT_MAX_BYTES = 8 * 1024 * 1024


class ImportSourceError(ValueError):
    """Safe public diagnostic; never includes input or provider exception text."""

    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class TranscriptionResult:
    transcript: Transcript
    source_coverage: SourceCoverage = SourceCoverage.UNKNOWN
    model_id: str = "configured-transcription"
    synthetic: bool = False


class TranscriptionAdapter(Protocol):
    def transcribe(
        self, data: bytes, *, media_format: Literal["wav", "mp3"]
    ) -> TranscriptionResult: ...


@dataclass(frozen=True)
class ParsedSegment:
    source_id: str
    segment_key: str
    source_message_id: str
    occurred_at: datetime
    transcript: str
    normalized_transcript: Transcript
    client_type: ClientType = ClientType.UNKNOWN
    category: Category | None = None
    outcome: Outcome = Outcome.UNDETERMINED
    source_coverage: SourceCoverage = SourceCoverage.UNKNOWN

    @property
    def replies(self) -> list[Reply]:
        return self.normalized_transcript.replies


@dataclass(frozen=True)
class ParsedInput:
    fingerprint: str
    media_format: MediaFormat
    source_id: str
    detected_segments: int
    segments: list[ParsedSegment]
    errors: list[ImportSegmentError]
    transcription: TranscriptionResult | None = None


def canonical_transcript(transcript: Transcript) -> str:
    """Only normalize core whitespace/null defaults, never drop roles/IDs/timing."""
    normalized = Transcript.model_validate(transcript.model_dump())
    return json.dumps(
        normalized.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def transcript_to_txt(transcript: Transcript) -> str:
    roles = {"manager": "МЕНЕДЖЕР", "visitor": "ПОСЕТИТЕЛЬ", "unknown": "НЕИЗВЕСТНО"}
    lines = []
    for reply in transcript.replies:
        if "\n" in reply.text or "\r" in reply.text:
            raise ImportSourceError(
                422, "invalid_replies", "Реплика должна занимать одну строку."
            )
        timing = (
            f"@{reply.start_ms}-{reply.end_ms} | " if reply.start_ms is not None else ""
        )
        lines.append(f"{reply.id} | {roles[reply.role]} | {timing}{reply.text}")
    return "\n".join(lines) + "\n"


def _utf8_identifier(value: str) -> bool:
    if not value.strip() or value != value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def source_message_id(source_id: str, segment_key: str) -> str:
    if not _utf8_identifier(source_id):
        raise ImportSourceError(422, "invalid_source_id", "Некорректный ID источника.")
    if not _utf8_identifier(segment_key):
        raise ImportSourceError(422, "boundary_required", "Некорректный ключ визита.")
    identity = json.dumps(
        ["signal-manual-v1", source_id, segment_key],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "signal-manual-v1:" + sha256(identity.encode("utf-8")).hexdigest()


def aware_utc(value: object) -> datetime:
    try:
        if isinstance(value, datetime):
            result = value
        elif isinstance(value, str):
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            raise ValueError
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(UTC)
    except (ValueError, OverflowError):
        raise ImportSourceError(
            422, "occurred_at_required", "Нужно время визита с часовым поясом."
        ) from None


def validate_classification(category: Category | None, outcome: Outcome) -> None:
    allowed = {
        Category.GREEN: {Outcome.APPLICATION_CREATED},
        Category.GRAY: {Outcome.OTHER},
        Category.RED: {Outcome.APPLICATION_DECLINED, Outcome.CONTRACT_TERMINATION},
    }
    if outcome != Outcome.UNDETERMINED and (
        category is None or outcome not in allowed[category]
    ):
        raise ImportSourceError(
            422, "invalid_classification", "Недопустимое сочетание категории и исхода."
        )


class _Visit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    segmentKey: str = "single"
    occurredAt: str | None = None
    transcript: str | None = None
    replies: list[dict[str, object]] | None = None
    clientType: str = "unknown"
    category: str | None = None
    outcome: str = "undetermined"
    sourceCoverage: str | None = None


def _fixture_coverage(transcript: Transcript) -> SourceCoverage:
    # Bundled reports are teaching inputs, not model answers to arbitrary text.
    from skynet_llm.viewer import load_examples

    key = canonical_transcript(transcript)
    for example in load_examples():
        payload = example["payload"]
        fixture = Transcript.model_validate(payload["result"]["transcript"])
        if canonical_transcript(fixture) == key:
            return SourceCoverage(payload["source_coverage"])
    return SourceCoverage.UNKNOWN


def _parse_visit(
    raw: object, source_id: str, fallback_time: object, *, multi: bool
) -> ParsedSegment:
    if not isinstance(raw, dict):
        raise ImportSourceError(422, "invalid_segment", "Визит должен быть объектом.")
    if multi and (
        not isinstance(raw.get("segmentKey"), str) or not raw["segmentKey"].strip()
    ):
        raise ImportSourceError(
            422, "boundary_required", "Нужен устойчивый ключ границы визита."
        )
    try:
        visit = _Visit.model_validate(raw)
    except ValidationError:
        raise ImportSourceError(
            422, "invalid_segment", "Некорректная структура визита."
        ) from None
    if not _utf8_identifier(visit.segmentKey):
        raise ImportSourceError(422, "boundary_required", "Некорректный ключ визита.")
    occurred = aware_utc(
        visit.occurredAt if visit.occurredAt is not None else fallback_time
    )
    try:
        if (visit.transcript is None) == (visit.replies is None):
            raise ValueError
        transcript = (
            parse_consultation(visit.transcript)
            if visit.transcript is not None
            else Transcript.model_validate({"replies": visit.replies})
        )
        text = visit.transcript or transcript_to_txt(transcript)
        text.encode("utf-8")
        # Both entry forms must survive the same core TXT boundary unchanged.
        if canonical_transcript(parse_consultation(text)) != canonical_transcript(
            transcript
        ):
            raise ValueError
    except (ValueError, ValidationError):
        raise ImportSourceError(
            422, "invalid_replies", "Некорректные реплики или границы визита."
        ) from None
    try:
        client = ClientType(visit.clientType)
        category = Category(visit.category) if visit.category is not None else None
        outcome = Outcome(visit.outcome)
        coverage = (
            SourceCoverage(visit.sourceCoverage)
            if visit.sourceCoverage is not None
            else _fixture_coverage(transcript)
        )
    except ValueError:
        raise ImportSourceError(
            422, "invalid_classification", "Неизвестная классификация визита."
        ) from None
    validate_classification(category, outcome)
    return ParsedSegment(
        source_id=source_id,
        segment_key=visit.segmentKey,
        source_message_id=source_message_id(source_id, visit.segmentKey),
        occurred_at=occurred,
        transcript=text,
        normalized_transcript=transcript,
        client_type=client,
        category=category,
        outcome=outcome,
        source_coverage=coverage,
    )


def _validate_wav(data: bytes) -> None:
    try:
        if len(data) < 44 or struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
            raise ValueError
        # Check chunk extents too: wave.readframes alone tolerates truncated PCM.
        pos = 12
        while pos < len(data):
            if pos + 8 > len(data):
                raise ValueError
            size = struct.unpack_from("<I", data, pos + 4)[0]
            pos += 8 + size + size % 2
        if pos != len(data):
            raise ValueError
        with wave.open(io.BytesIO(data), "rb") as audio:
            frames = audio.getnframes()
            if frames <= 0 or audio.getframerate() <= 0:
                raise ValueError
            expected = frames * audio.getnchannels() * audio.getsampwidth()
            if len(audio.readframes(frames)) != expected:
                raise ValueError
    except (EOFError, ValueError, wave.Error, struct.error):
        raise ImportSourceError(
            422, "invalid_audio", "Некорректный или неполный WAV."
        ) from None


def _is_mp3(data: bytes) -> bool:
    pos = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or any(byte & 0x80 for byte in data[6:10]):
            return False
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | byte
        pos = 10 + size + (10 if data[5] & 0x10 else 0)
    # A real MPEG audio frame header, not merely "ID3" or arbitrary FF bytes.
    if len(data) < pos + 4:
        return False
    a, b, c, d = data[pos : pos + 4]
    return (
        a == 0xFF
        and b & 0xE0 == 0xE0
        and (b >> 3) & 3 != 1
        and (b >> 1) & 3 != 0
        and (c >> 4) not in {0, 15}
        and (c >> 2) & 3 != 3
        and d & 3 != 2
    )


def parse_upload(
    filename: str,
    data: bytes,
    source_occurred_at: datetime | str | None = None,
    transcriber: TranscriptionAdapter | None = None,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_segments: int = 100,
) -> ParsedInput:
    """Parse actual content; recover per-visit failures without dropping good visits."""
    if max_bytes <= 0 or max_segments <= 0:
        raise ValueError("limits must be positive")
    if len(data) > max_bytes:
        raise ImportSourceError(413, "payload_too_large", "Превышен размер материала.")
    if not data:
        raise ImportSourceError(422, "invalid_content", "Материал пуст.")
    fingerprint = sha256(data).hexdigest()
    suffix = Path(filename).suffix.lower()
    transcription = None
    txt_boundary_required = False
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        media_format: MediaFormat = "wav"
        _validate_wav(data)
    elif _is_mp3(data):
        media_format = "mp3"
    else:
        media_format = "txt"
        if suffix in {".wav", ".mp3"} or data.startswith((b"RIFF", b"ID3")):
            raise ImportSourceError(
                415, "unsupported_media_type", "Формат аудио не подтверждён."
            )
    if media_format == "wav" or media_format == "mp3":
        from .demo_audio import TeachingTranscriptionAdapter

        try:
            transcription = TeachingTranscriptionAdapter().transcribe(
                data, media_format=media_format
            )
        except ImportSourceError:
            if transcriber is None:
                raise
            try:
                transcription = transcriber.transcribe(data, media_format=media_format)
            except Exception:
                raise ImportSourceError(
                    422, "transcription_failed", "Не удалось получить расшифровку."
                ) from None
        try:
            normalized = Transcript.model_validate(
                transcription.transcript.model_dump()
            )
            text = transcript_to_txt(normalized)
            audio_coverage = SourceCoverage(transcription.source_coverage)
            if not transcription.model_id.strip():
                raise ValueError
        except (ValueError, AttributeError):
            raise ImportSourceError(
                422, "transcription_failed", "Провайдер вернул непригодные реплики."
            ) from None
        raw_visits: list[object] = [
            {
                "transcript": text,
                "sourceCoverage": audio_coverage.value,
            }
        ]
        source_id = fingerprint
        multi = False
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            status = 422 if suffix in {".txt", ".json"} else 415
            raise ImportSourceError(
                status, "invalid_encoding", "Нужен текст UTF-8 или учебное аудио."
            ) from None
        if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
            raise ImportSourceError(
                415, "unsupported_media_type", "Бинарный формат не поддерживается."
            )
        if suffix == ".json" or text.lstrip().startswith(("{", "[")):
            media_format = "json"
            try:
                document = json.loads(text)
                if not isinstance(document, dict):
                    raise ValueError
                json_source_id = document.get("sourceId")
                if not isinstance(json_source_id, str) or not _utf8_identifier(
                    json_source_id
                ):
                    raise ValueError
                source_id = json_source_id
                if "visits" in document:
                    if set(document) != {"sourceId", "visits"}:
                        raise ValueError
                    raw_visits = document["visits"]
                    if not isinstance(raw_visits, list) or not raw_visits:
                        raise ValueError
                else:
                    raw_visits = [
                        {
                            key: value
                            for key, value in document.items()
                            if key != "sourceId"
                        }
                    ]
            except (ValueError, RecursionError):
                raise ImportSourceError(
                    422, "invalid_json", "Нужен JSON с sourceId и визитами."
                ) from None
            multi = len(raw_visits) > 1
        else:
            source_id = fingerprint
            raw_visits = [{"transcript": text}]
            multi = False
            ids = re.findall(r"^(R[0-9]{3,})\s*\|", text, flags=re.MULTILINE)
            txt_boundary_required = len(ids) != len(set(ids)) or bool(
                re.search(
                    r"^(?:---.*|#{1,3}\s*(?:visit|визит)\b.*)$",
                    text,
                    flags=re.MULTILINE | re.IGNORECASE,
                )
            )
    if len(raw_visits) > max_segments:
        raise ImportSourceError(413, "too_many_segments", "Слишком много визитов.")
    keys = Counter(
        raw.get("segmentKey", "single")
        for raw in raw_visits
        if isinstance(raw, dict) and isinstance(raw.get("segmentKey", "single"), str)
    )
    segments = []
    errors = []
    for raw in raw_visits:
        key = (
            raw.get("segmentKey", None if multi else "single")
            if isinstance(raw, dict)
            else None
        )
        safe_key = key if isinstance(key, str) and _utf8_identifier(key) else None
        try:
            if txt_boundary_required:
                raise ImportSourceError(
                    422,
                    "boundary_required",
                    "Для нескольких визитов нужен JSON с ключами и временем сегментов.",
                )
            if safe_key is not None and keys[safe_key] > 1:
                raise ImportSourceError(
                    422, "boundary_required", "Ключи визитов должны быть уникальны."
                )
            segments.append(
                _parse_visit(
                    raw,
                    source_id,
                    None if multi else source_occurred_at,
                    multi=multi,
                )
            )
        except ImportSourceError as error:
            errors.append(
                ImportSegmentError(
                    segment_key=safe_key,
                    code=error.code,
                    message=error.message,
                    retryable=False,
                )
            )
    return ParsedInput(
        fingerprint=fingerprint,
        media_format=media_format,
        source_id=source_id,
        detected_segments=len(raw_visits),
        segments=segments,
        errors=errors,
        transcription=transcription,
    )
