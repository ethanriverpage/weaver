"""Test isolation and shared fixtures.

- The suite runs against a throwaway database: a temp SQLite file by default, or the Postgres
  database named by WEAVER_TEST_DATABASE_URL (CI runs both). It is migrated once per session
  with Alembic, so the tests also exercise the migrations, and every table is emptied before
  each test.
- WEAVER_ENV=test is the only mode in which `ContactStore.reset()` runs without force=True, and
  WEAVER_DATABASE_URL points at the throwaway database, so code that falls back to
  `get_settings()` can't reach `data/weaver.db` either.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="weaver-tests-"))
TEST_DATABASE_URL = os.getenv("WEAVER_TEST_DATABASE_URL") or f"sqlite+pysqlite:///{_TEST_DB_DIR / 'weaver.db'}"

os.environ["WEAVER_ENV"] = "test"
os.environ["WEAVER_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["WEAVER_TENANT_SLUG"] = "default"
os.environ["WEAVER_ADMIN_USERNAME"] = "admin"
os.environ["WEAVER_ADMIN_PASSWORD"] = "test-admin-password"
os.environ["WEAVER_AUTO_MIGRATE"] = "false"
# Tests drive jobs explicitly; a background loop would race them.
os.environ["WEAVER_SCHEDULER"] = "off"
# Most tests check what waits for review; tests/test_auto_merge.py turns auto-merge on.
os.environ["WEAVER_AUTO_MERGE"] = "false"
# Microsoft Graph is an in-memory FakeGraph per account unless a test switches to "live" + respx.
os.environ["WEAVER_GRAPH_TRANSPORT"] = "fake"
os.environ["WEAVER_GOOGLE_TRANSPORT"] = "fake"
# A fixed key, so no test ever generates data/.weaver-secret-key in the repo.
os.environ["WEAVER_SECRET_KEY"] = "test-secret-key-" + "x" * 32


@pytest.fixture(scope="session")
def settings():
    from app.core.config import get_settings

    return get_settings()


@pytest.fixture(scope="session")
def _migrated_store(settings):
    from app.core.storage import ContactStore
    from app.db.migrate import ensure_schema

    ensure_schema(settings.database_url)
    store = ContactStore(settings.database_url, default_region=settings.default_region)
    yield store
    store.dispose()


@pytest.fixture
def store(_migrated_store):
    _migrated_store.reset()
    return _migrated_store


@pytest.fixture
def services(settings, store):
    from app.core.container import build_services

    return build_services(settings, store)


@pytest.fixture
def app(settings, services):
    from app.main import create_app

    return create_app(settings, services)


@pytest.fixture
def tmp_database_url(tmp_path):
    """A second, migrated, empty SQLite database for persistence tests."""
    from app.db.migrate import ensure_schema

    url = f"sqlite+pysqlite:///{tmp_path / 'weaver.db'}"
    ensure_schema(url)
    return url


def pytest_collection_modifyitems(config, items):
    """Browser tests need Chromium and a built console: they run only when asked for (`-m browser`)."""
    if "browser" in (config.option.markexpr or ""):
        return
    skip = pytest.mark.skip(reason="browser test: opt in with `pytest -m browser`")
    for item in items:
        if "browser" in item.keywords:
            item.add_marker(skip)


def pytest_report_header(config):
    return f"weaver test database: {TEST_DATABASE_URL.split('@')[-1]}"


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_DB_DIR, ignore_errors=True)
