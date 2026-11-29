"""Bounded STT API contract and explicit, model-specific voice enrollment."""

import json
import math
import os
import sqlite3
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .storage import utc_now

Finite = Annotated[float, Field(allow_inf_nan=False)]


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: Annotated[Finite, Field(ge=0)]
    end: Annotated[Finite, Field(gt=0)]
    speaker: str | None
    text: Annotated[str, Field(min_length=1, max_length=100000)]

    @model_validator(mode="after")
    def interval(self):
        if self.end <= self.start or not self.text.strip():
            raise ValueError("Некорректный сегмент STT")
        return self


class Transcription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["skynet.stt.v1"] = "skynet.stt.v1"
    language: Literal["ru"]
    duration: Annotated[Finite, Field(gt=0, le=3600)]
    model: str
    embedding_model: str
    segments: Annotated[list[Segment], Field(max_length=100000)]
    embeddings: dict[str, list[Finite]]
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def bounds(self):
        if any(s.end > self.duration + 0.1 for s in self.segments):
            raise ValueError("Таймкод за пределами аудио")
        for vector in self.embeddings.values():
            unit_vector(vector)
        return self


def unit_vector(vector):
    if not 2 <= len(vector) <= 4096 or not all(math.isfinite(v) for v in vector):
        raise ValueError("Некорректный голосовой вектор")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm < 1e-12:
        raise ValueError("Пустой голосовой вектор")
    return [v / norm for v in vector]


def transcribe(path: Path, config) -> Transcription:
    url = httpx.URL(config.stt_url)
    if (
        not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (
                url.scheme == "http"
                and (
                    url.host in {"127.0.0.1", "localhost", "::1"}
                    or (
                        url.host == "stt" and os.getenv("SKYNET_DOCKER_INTERNAL") == "1"
                    )
                )
            )
        )
    ):
        raise ValueError("STT URL: HTTPS либо HTTP на localhost, без пароля и query")
    headers = {
        "Content-Type": "audio/wav",
        "Content-Length": str(path.stat().st_size),
    }
    token = os.getenv("SKYNET_STT_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with (
        path.open("rb") as audio,
        httpx.Client(timeout=config.stt_timeout_seconds, trust_env=False) as client,
        client.stream(
            "POST", str(url).rstrip("/") + "/transcribe", content=audio, headers=headers
        ) as response,
    ):
        if response.status_code != 200:
            raise RuntimeError(f"STT вернул HTTP {response.status_code}")
        parts, size = [], 0
        for block in response.iter_bytes():
            size += len(block)
            if size > 16 * 1024 * 1024:
                raise ValueError("Ответ STT превышает 16 MiB")
            parts.append(block)
    return Transcription.model_validate_json(b"".join(parts))


def connect_profiles(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / "speakers.sqlite3", timeout=10)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS profiles ("
        "person_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, "
        "model TEXT NOT NULL, vector TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    return connection


def enroll(root, result, person_id, name, role, *, replace=False):
    if not person_id.strip() or not name.strip() or role not in {"manager", "visitor"}:
        raise ValueError("Нужны ID, имя и роль manager/visitor")
    labels = {s.speaker for s in result.segments}
    if len(labels) != 1 or None in labels or result.warnings:
        raise ValueError("Образец должен содержать один уверенно выделенный голос")
    label = next(iter(labels))
    speech = sum(s.end - s.start for s in result.segments)
    if speech < 10 or label not in result.embeddings:
        raise ValueError("Нужно не менее 10 секунд распознанной речи одного человека")
    vector = unit_vector(result.embeddings[label])
    connection = connect_profiles(Path(root))
    try:
        with connection:
            if replace:
                connection.execute(
                    "DELETE FROM profiles WHERE person_id=?", (person_id,)
                )
            try:
                connection.execute(
                    "INSERT INTO profiles VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        person_id,
                        name,
                        role,
                        result.embedding_model,
                        json.dumps(vector),
                        utc_now(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise ValueError(
                    "ID уже зарегистрирован; для замены укажите --replace"
                ) from None
    finally:
        connection.close()


def identify(root, result, config):
    connection = connect_profiles(Path(root))
    try:
        profiles = connection.execute(
            "SELECT person_id, name, role, vector FROM profiles WHERE model=?",
            (result.embedding_model,),
        ).fetchall()
    finally:
        connection.close()
    identities = {}
    labels = {s.speaker for s in result.segments if s.speaker is not None}
    for label in sorted(labels):
        identity = {
            "person_id": None,
            "name": None,
            "role": "unknown",
            "similarity": None,
        }
        speech = sum(s.end - s.start for s in result.segments if s.speaker == label)
        if label in result.embeddings and speech >= config.min_identity_speech_seconds:
            vector = unit_vector(result.embeddings[label])
            scores = []
            for person_id, name, role, stored in profiles:
                reference = unit_vector(json.loads(stored))
                if len(reference) != len(vector):
                    continue
                score = sum(a * b for a, b in zip(vector, reference, strict=True))
                scores.append((score, person_id, name, role))
            scores.sort(reverse=True)
            if (
                scores
                and scores[0][0] >= config.speaker_threshold
                and (
                    len(scores) == 1
                    or scores[0][0] - scores[1][0] >= config.speaker_margin
                )
            ):
                score, person_id, name, role = scores[0]
                identity.update(
                    person_id=person_id, name=name, role=role, similarity=score
                )
        identities[label] = identity
    # Two local voices matching one profile is ambiguous, not a role assignment.
    matched = [v["person_id"] for v in identities.values() if v["person_id"]]
    for identity in identities.values():
        if identity["person_id"] and matched.count(identity["person_id"]) > 1:
            identity.update(person_id=None, name=None, role="unknown", similarity=None)
    managers = [label for label, v in identities.items() if v["role"] == "manager"]
    if (
        len(labels) == 2
        and len(managers) == 1
        and all(s.speaker for s in result.segments)
    ):
        other = next(label for label in labels if label != managers[0])
        if identities[other]["role"] == "unknown":
            identities[other]["role"] = "visitor"
    return identities
