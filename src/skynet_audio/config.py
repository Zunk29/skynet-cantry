"""Validated audio settings; all paths are relative to the config file."""

import json
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .phrases import tokens

Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class AudioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    data_dir: str = ".local/audio"
    manager_external_id: str = Field(default="manager-001", min_length=1)
    start_phrases: list[str] = Field(
        default_factory=lambda: ["добрый день", "добрый вечер", "доброе утро"],
        min_length=1,
    )
    end_phrases: list[str] = Field(
        default_factory=lambda: ["до свидания"], min_length=1
    )
    stt_url: str = "http://127.0.0.1:9000"
    stt_timeout_seconds: Positive = 1800.0
    speaker_threshold: Annotated[float, Field(gt=0, lt=1)] = 0.55
    speaker_margin: Annotated[float, Field(gt=0, lt=1)] = 0.10
    min_identity_speech_seconds: Positive = 5.0
    retry_seconds: Positive = 60.0
    max_attempts: Annotated[int, Field(ge=1, le=100)] = 5

    @model_validator(mode="after")
    def check_settings(self):
        if any(not tokens(p) for p in self.start_phrases + self.end_phrases):
            raise ValueError("Фразы должны содержать слова")
        if set(map(tokens, self.start_phrases)) & set(map(tokens, self.end_phrases)):
            raise ValueError("Начальные и конечные фразы должны различаться")
        return self


def load_config(path: Path) -> AudioConfig:
    path = path.resolve()
    config = AudioConfig.model_validate(
        json.loads(path.read_text(encoding="utf-8-sig"))
    )
    return config.model_copy(
        update={"data_dir": str((path.parent / config.data_dir).resolve())}
    )
