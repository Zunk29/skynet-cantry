"""Validated audio settings; all paths are relative to the config file."""

import json
import os
from pathlib import Path
from typing import Annotated

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class AudioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    data_dir: str = ".local/audio"
    vosk_model: str = ".local/models/vosk-model-small-ru-0.22"
    device: int | str | None = None
    shift_id: str | None = None
    manager_external_id: str = Field(default="manager-001", min_length=1)
    start_phrases: list[str] = Field(
        default_factory=lambda: ["добрый день", "добрый вечер", "доброе утро"],
        min_length=1,
    )
    end_phrases: list[str] = Field(
        default_factory=lambda: ["до свидания"], min_length=1
    )
    pre_roll_seconds: Annotated[Positive, Field(le=60)] = 5.0
    closing_silence_seconds: Positive = 3.0
    farewell_tail_seconds: Annotated[Positive, Field(le=30)] = 5.0
    silence_timeout_seconds: Positive = 90.0
    max_duration_seconds: Annotated[Positive, Field(le=1800)] = 1800.0
    vad_mode: Annotated[int, Field(ge=0, le=3)] = 2
    stt_url: str = "http://127.0.0.1:9000"
    stt_timeout_seconds: Positive = 1800.0
    speaker_threshold: Annotated[float, Field(gt=0, lt=1)] = 0.55
    speaker_margin: Annotated[float, Field(gt=0, lt=1)] = 0.10
    min_identity_speech_seconds: Positive = 5.0
    retry_seconds: Positive = 60.0
    max_attempts: Annotated[int, Field(ge=1, le=100)] = 5

    @model_validator(mode="after")
    def check_settings(self):
        from .capture import tokens

        if any(not tokens(p) for p in self.start_phrases + self.end_phrases):
            raise ValueError("Фразы должны содержать слова")
        if self.pre_roll_seconds >= self.max_duration_seconds:
            raise ValueError("Буфер должен быть короче максимальной записи")
        if self.closing_silence_seconds >= self.silence_timeout_seconds:
            raise ValueError("Пауза завершения должна быть короче аварийной")
        if set(map(tokens, self.start_phrases)) & set(map(tokens, self.end_phrases)):
            raise ValueError("Начальные и конечные фразы должны различаться")
        return self


def load_config(path: Path) -> AudioConfig:
    path = path.resolve()
    config = AudioConfig.model_validate(
        json.loads(path.read_text(encoding="utf-8-sig"))
    )
    vosk_model = os.environ.get("SKYNET_VOSK_MODEL")
    env_path = Path.cwd() / ".env"
    if vosk_model is None and env_path.is_file():
        vosk_model = dotenv_values(
            env_path, encoding="utf-8-sig", interpolate=False
        ).get("SKYNET_VOSK_MODEL")
    model_path = (vosk_model or "").strip() or config.vosk_model
    return config.model_copy(
        update={
            "data_dir": str((path.parent / config.data_dir).resolve()),
            "vosk_model": str((path.parent / model_path).resolve()),
        }
    )
