"""Bundled prompt composition with JSON Schema and a separate JSON data payload."""

import json
from pathlib import Path

from pydantic import BaseModel

RESOURCES = Path(__file__).with_name("resources")
PROMPT_VERSION = "skynet-txt-prompts-3.4"


def load_prompt(*names: str) -> str:
    directory = RESOURCES / "prompts"
    return "\n\n".join(
        (directory / f"{name}.txt").read_text(encoding="utf-8").strip()
        for name in names
    )


def with_schema(instructions: str, model: type[BaseModel]) -> str:
    schema = json.dumps(model.model_json_schema(), ensure_ascii=False)
    return f"{instructions}\n\nОтвет только JSON по схеме:\n{schema}"
