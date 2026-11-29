"""Command-line entry point for one TXT consultation."""

import json
import os
import sys
from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .agent import COVERAGE, DEFAULT_CONFIG, analyze_txt
from .presentation import TxtAnalysis


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("txt", type=Path, nargs="?")
    parser.add_argument("--schema", action="store_true", help="export the JSON Schema")
    parser.add_argument("--source-coverage", choices=COVERAGE, default="unknown")
    parser.add_argument("--visit-id")
    parser.add_argument("--shift-id")
    parser.add_argument("--category", choices=("green", "gray", "red"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--checklist-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--store", action="store_true", help="save to DATABASE_URL after analysis"
    )
    parser.add_argument("--work-session-id", type=int)
    parser.add_argument("--source-message-id")
    parser.add_argument("--occurred-at", type=datetime.fromisoformat)
    parser.add_argument("--client-id")
    parser.add_argument("--application-id")
    args = parser.parse_args(argv)
    if args.schema == (args.txt is not None):
        parser.error("Укажите один TXT или --schema")
    try:
        database_url = None
        if args.store:
            if (
                args.schema
                or args.work_session_id is None
                or not args.source_message_id
                or args.occurred_at is None
            ):
                raise ValueError(
                    "Для --store нужны TXT, --work-session-id, --source-message-id и --occurred-at"
                )
            if args.occurred_at.tzinfo is None or args.occurred_at.utcoffset() is None:
                raise ValueError(
                    "В --occurred-at укажите часовой пояс, например +03:00"
                )
            settings = dotenv_values(
                Path.cwd() / ".env", encoding="utf-8-sig", interpolate=False
            )
            database_url = os.environ.get("DATABASE_URL", settings.get("DATABASE_URL"))
            if not database_url:
                raise ValueError("Для --store задайте DATABASE_URL")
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
                category=args.category,
                config_path=args.config,
                checklist_version=args.checklist_version,
            )
        )
        encoded = json.dumps(payload, ensure_ascii=not args.output, indent=2) + "\n"
        if database_url is not None:
            from .db import store_analysis

            engine = create_engine(database_url)
            try:
                with Session(engine) as session, session.begin():
                    store_analysis(
                        session,
                        payload,
                        work_session_id=args.work_session_id,
                        source_message_id=args.source_message_id,
                        occurred_at=args.occurred_at,
                        transcript=args.txt.read_text(encoding="utf-8-sig"),
                        category=args.category,
                        external_client_id=args.client_id,
                        external_application_id=args.application_id,
                    )
            finally:
                engine.dispose()
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Не удалось обработать TXT: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError:
        print(
            "Не удалось сохранить результат в БД. Проверьте подключение, схему и уникальность ключа источника.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
