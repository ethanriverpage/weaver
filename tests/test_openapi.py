"""The committed OpenAPI document, from which the console's types are generated, matches the app."""

from __future__ import annotations

from app.openapi import DEFAULT_PATH, render


def test_committed_openapi_document_is_current():
    assert DEFAULT_PATH.read_text() == render(), "the API changed: run `uv run python -m app.openapi && (cd frontend && npm run gen:api)`"


def test_every_json_operation_declares_its_response():
    import json

    untyped = []
    for path, operations in json.loads(render())["paths"].items():
        for method, operation in operations.items():
            for status, response in operation.get("responses", {}).items():
                schema = response.get("content", {}).get("application/json", {}).get("schema")
                if status.startswith("2") and schema == {}:
                    untyped.append(f"{method.upper()} {path}")
    assert untyped == []
