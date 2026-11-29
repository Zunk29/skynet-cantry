"""Check a PostgreSQL connection by running SELECT 1."""

import os
import sys
from pathlib import Path


def main() -> int:
    try:
        import psycopg
        from dotenv import dotenv_values
    except ImportError:
        print(
            'Install dependencies with: python -m pip install -e ".[postgres]"',
            file=sys.stderr,
        )
        return 2

    dsn = os.environ.get("DATABASE_URL", "").strip()
    env_file = Path.cwd() / ".env"
    if not dsn and env_file.is_file():
        try:
            values = dotenv_values(env_file, encoding="utf-8-sig", interpolate=False)
        except (OSError, UnicodeError):
            print("Could not read .env as UTF-8.", file=sys.stderr)
            return 2
        dsn = (values.get("DATABASE_URL") or "").strip()
    if not dsn:
        print("Set DATABASE_URL in the environment or .env.", file=sys.stderr)
        return 2

    try:
        with psycopg.connect(
            dsn.replace("postgresql+psycopg://", "postgresql://", 1),
            connect_timeout=5,
            autocommit=True,
        ) as connection:
            result = connection.execute("SELECT 1").fetchone()
    except (psycopg.Error, ValueError) as error:
        print(
            f"PostgreSQL check failed ({type(error).__name__}). "
            "Verify the address, credentials and TLS settings.",
            file=sys.stderr,
        )
        return 1
    if result != (1,):
        print("PostgreSQL returned an unexpected result for SELECT 1.", file=sys.stderr)
        return 1
    print("PostgreSQL connection OK (SELECT 1).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
