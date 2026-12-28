"""`python -m app.openapi [path]`: write the API's OpenAPI document (default frontend/openapi.json).

The console's TypeScript types are generated from that file (`npm run gen:api`), and
tests/test_openapi.py fails when it no longer matches the app, so the two can't drift.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.core.config import Settings

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "frontend" / "openapi.json"


def document() -> dict:
    from app.main import create_app

    # The document doesn't depend on configuration; an in-memory app is enough to build it.
    settings = Settings(environment="test", database_url="sqlite+pysqlite:///:memory:", scheduler_enabled=False, auto_migrate=False, admin_password="openapi-export-only-never-served")
    return create_app(settings).openapi()


def render() -> str:
    return json.dumps(document(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    path.write_text(render())
    print(path)


if __name__ == "__main__":
    main()
