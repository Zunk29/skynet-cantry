"""Create absent tables from SQLAlchemy metadata; never drop or migrate existing tables."""

import os
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine

from skynet_llm.db import Base
from skynet_llm.signal.sql_repository import SignalState  # noqa: F401 - register runtime table


def main():
    settings = dotenv_values(
        Path.cwd() / ".env", encoding="utf-8-sig", interpolate=False
    )
    url = os.environ.get("DATABASE_URL", settings.get("DATABASE_URL"))
    if not url:
        raise SystemExit("Set DATABASE_URL first")
    engine = create_engine(url)
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    print("Database tables are ready; existing tables were not migrated.")


if __name__ == "__main__":
    main()
