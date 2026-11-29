"""Check static OpenAPI schemas against DTOs, or print regenerated schema entries.

Run with PYTHONPATH=src. The HTTP contract remains static: this is not a server.
Route declarations intentionally live in openapi.yaml, not in a second router.
"""

from __future__ import annotations

import argparse
import json
from enum import StrEnum
from pathlib import Path

from pydantic import TypeAdapter
from pydantic.json_schema import models_json_schema

from skynet_llm.signal import dto

ROOT = Path(__file__).resolve().parent


def schemas() -> dict:
    models = [
        value
        for name in dto.__all__
        if isinstance(value := getattr(dto, name), type)
        and issubclass(value, dto.DTO)
        and value not in {dto.DTO, dto.Page}
    ]
    _, document = models_json_schema(
        [(model, "validation") for model in models],
        ref_template="#/components/schemas/{model}",
        by_alias=True,
    )
    result = document["$defs"]
    # Keep subclass-required nullable fields and JSON Schema conditionals intact:
    # ConversionMetric is not interchangeable with the count-only Metric payload.
    for name in ("visitToApplication", "applicationToConnection"):
        if result["Sales"]["properties"][name] != {
            "$ref": "#/components/schemas/ConversionMetric"
        }:
            raise ValueError("Sales conversions must use ConversionMetric")
    for name in dto.__all__:
        value = getattr(dto, name)
        if isinstance(value, type) and issubclass(value, StrEnum):
            result[name] = TypeAdapter(value).json_schema()
    result["ImportUpload"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["workSessionId", "file"],
        "properties": {
            "archiveMode": {
                "type": "string",
                "enum": ["text", "audio"],
                "default": "text",
            },
            "workSessionId": {
                "type": "string",
                "pattern": "^[1-9][0-9]{0,18}$",
            },
            "file": {
                "type": "string",
                "format": "binary",
                "description": "UTF-8 TXT/JSON replies or teaching WAV/MP3.",
            },
            "sourceOccurredAt": {
                "anyOf": [
                    {"type": "string", "format": "date-time"},
                    {"type": "null"},
                ]
            },
        },
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    result = schemas()
    if args.write:
        import yaml
        from fastapi import FastAPI

        from skynet_llm.signal.production import mount_runtime

        path = ROOT / "openapi.yaml"
        previous = path.read_text(encoding="utf-8")
        app = FastAPI()
        mount_runtime(app, None, lambda: None)
        runtime = app.openapi()["paths"]
        for route in runtime.values():
            for operation in route.values():
                operation["x-roles"] = ["manager", "supervisor"]
                for status in ("401", "403", "404", "422", "500"):
                    operation["responses"][status] = {
                        "$ref": f"#/components/responses/{status}"
                    }
        additions = {
            key.removeprefix("/api/v2"): value for key, value in runtime.items()
        }
        head = previous.split("  schemas:\n", 1)[0]
        # Keep the established hand-written contract and refresh only additions/schemas.
        if "\n  /runtime/context:" in head:
            begin = head.index("\n  /runtime/context:")
            end = head.index("\ncomponents:", begin)
            head = head[:begin] + head[end:]
        if additions:
            routes = yaml.safe_dump(additions, allow_unicode=True, sort_keys=False)
            head = head.replace(
                "components:\n",
                "".join("  " + line + "\n" for line in routes.splitlines())
                + "components:\n",
                1,
            )
        path.write_text(
            head
            + "  schemas:\n"
            + "".join(
                f"    {name}: {json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n"
                for name, schema in sorted(result.items())
            ),
            encoding="utf-8",
        )
    elif args.check:
        import yaml

        actual = yaml.safe_load((ROOT / "openapi.yaml").read_text())
        if actual["components"]["schemas"] != result:
            raise SystemExit("OpenAPI schema drift: update static schemas with DTOs")
    else:
        for name, schema in sorted(result.items()):
            print(f"    {name}: {json.dumps(schema, ensure_ascii=False)}")


if __name__ == "__main__":
    main()
