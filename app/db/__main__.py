"""`python -m app.db upgrade|current|heads`: database migrations without an alembic.ini."""

from __future__ import annotations

import argparse
import logging

from sqlalchemy import create_engine

from app.core.config import get_settings
from app.db.migrate import current_revision, ensure_schema, head_revision


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.db")
    parser.add_argument("command", choices=["upgrade", "current", "heads"])
    parser.add_argument("--database-url", help="defaults to WEAVER_DATABASE_URL")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    url = args.database_url or get_settings().database_url

    if args.command == "upgrade":
        print(ensure_schema(url))
    elif args.command == "current":
        engine = create_engine(url)
        print(current_revision(engine) or "(none)")
        engine.dispose()
    else:
        print(head_revision())


if __name__ == "__main__":
    main()
