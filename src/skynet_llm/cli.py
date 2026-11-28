"""Command-line entry point for one TXT consultation."""

import json
import sys
from argparse import ArgumentParser
from pathlib import Path

from pydantic import ValidationError

from .agent import COVERAGE, DEFAULT_CONFIG, analyze_txt
from .guardrails import validation_summary
from .presentation import TxtAnalysis


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("txt", type=Path, nargs="?")
    parser.add_argument("--schema", action="store_true", help="export the JSON Schema")
    parser.add_argument("--source-coverage", choices=COVERAGE, default="unknown")
    parser.add_argument("--visit-id")
    parser.add_argument("--shift-id")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--checklist-version")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.schema == (args.txt is not None):
        parser.error("Укажите один TXT или --schema")
    try:
        if args.txt and args.output and args.output.resolve() == args.txt.resolve():
            raise ValueError("Путь результата должен отличаться от исходного TXT")
        payload = (
            TxtAnalysis.model_json_schema()
            if args.schema
            else analyze_txt(
                args.txt,
                source_coverage=args.source_coverage,
                visit_id=args.visit_id,
                shift_id=args.shift_id,
                config_path=args.config,
                checklist_version=args.checklist_version,
            )
        )
        encoded = json.dumps(payload, ensure_ascii=not args.output, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
    except ValidationError as exc:
        print(f"Данные не прошли проверку: {validation_summary(exc)}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError) as exc:
        print(f"Не удалось обработать TXT: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
