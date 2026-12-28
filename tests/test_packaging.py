"""The runtime image installs only [project.dependencies]; every import in app/ must be there.
(httpx was once only a dev dependency: the tests passed and the container failed to start.)"""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISTRIBUTION = {"PIL": "pillow", "argon2": "argon2-cffi", "psycopg": "psycopg", "multipart": "python-multipart", "prometheus_client": "prometheus-client", "yaml": "pyyaml", "dateutil": "python-dateutil", "recurring_ical_events": "recurring-ical-events"}
PROVIDED_BY = {"starlette": "fastapi"}  # installed with a declared dependency


def test_every_runtime_import_is_a_declared_dependency():
    declared = {dep.split("[")[0].split(">")[0].split("=")[0].split("<")[0].strip().lower() for dep in tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]}
    imported: set[str] = set()
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    third_party = {name for name in imported if name not in sys.stdlib_module_names and name not in ("app", "__future__")}
    missing = sorted(name for name in third_party if DISTRIBUTION.get(name, PROVIDED_BY.get(name, name)).lower() not in declared)
    assert missing == [], f"imported in app/ but not in [project.dependencies]: {missing}"
