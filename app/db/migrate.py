"""Programmatic Alembic: bring any database to the head revision."""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect

logger = logging.getLogger("weaver.db")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BASELINE_REVISION = "0001_baseline"


def alembic_config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config("sqlite://")).get_current_head()
    assert head is not None
    return head


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def ensure_schema(database_url: str) -> str:
    """Upgrade `database_url` to head. Returns the revision it ends on.

    Databases created by the pre-Alembic `metadata.create_all` (they have a `contacts` table but no
    `alembic_version`) are stamped at the baseline first, so their data is kept and only the newer
    migrations run.
    """
    _ensure_sqlite_parent(database_url)
    engine = create_engine(database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        config = alembic_config(database_url)
        if "contacts" in tables and "alembic_version" not in tables:
            logger.warning("Pre-migration database detected; stamping %s before upgrading", BASELINE_REVISION)
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")
        revision = current_revision(engine)
    finally:
        engine.dispose()
    assert revision is not None
    return revision


def _ensure_sqlite_parent(database_url: str) -> None:
    prefix = "sqlite+pysqlite:///" if database_url.startswith("sqlite+pysqlite:///") else "sqlite:///"
    if database_url.startswith(prefix) and database_url[len(prefix):] not in {"", ":memory:"}:
        Path(database_url[len(prefix):]).parent.mkdir(parents=True, exist_ok=True)
