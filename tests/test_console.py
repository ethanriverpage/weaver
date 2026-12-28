from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.web as web

DIST_INDEX = Path(web.FRONTEND_DIST) / "index.html"


@pytest.mark.skipif(not DIST_INDEX.exists(), reason="frontend not built; run `npm run build` in frontend/ (CI builds it first)")
def test_console_route_serves_built_frontend(app):
    with TestClient(app) as client:
        response = client.get("/console")
        assert response.status_code == 200
        assert "Weaver Console" in response.text
        deep_link = client.get("/console/contacts/some-id")
        assert deep_link.status_code == 200
        assert "Weaver Console" in deep_link.text


def test_console_route_explains_missing_build(app, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "FRONTEND_DIST", tmp_path)
    with TestClient(app) as client:
        response = client.get("/console")
    assert response.status_code == 503
    assert "not built" in response.text


def test_root_redirects_to_the_console(app):
    response = TestClient(app).get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/console"


@pytest.mark.parametrize(
    "path",
    [
        "/console/..%2F..%2Fpyproject.toml",
        "/console/..%2f..%2fpyproject.toml",
        "/console/%2e%2e/%2e%2e/pyproject.toml",
        "/console/%2e%2e%2f%2e%2e%2fpyproject.toml",
        "/console/..%2F..%2Fapp%2Fcore%2Fconfig.py",
        "/console/assets/..%2F..%2F..%2Fpyproject.toml",
        "/console/%2Fetc%2Fpasswd",
        "/console/..%2F..%2F..%2F..%2F..%2F..%2F..%2Fetc%2Fpasswd",
    ],
)
def test_console_never_serves_files_outside_the_build(app, tmp_path, monkeypatch, path):
    """Percent-encoded dot segments reach the route as `../`; they must not escape the dist folder."""
    # tmp/frontend/dist mirrors the real layout: `../../` from dist lands on decoys at tmp/.
    dist = tmp_path / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<title>Weaver Console</title>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'secret-neighbour'")
    (tmp_path / "app" / "core").mkdir(parents=True)
    (tmp_path / "app" / "core" / "config.py").write_text("secret-neighbour = True")
    monkeypatch.setattr(web, "FRONTEND_DIST", dist)
    client = TestClient(app)

    response = client.get(path)
    assert "secret-neighbour" not in response.text
    assert "root:" not in response.text
    assert "[project]" not in response.text
    assert response.status_code in {200, 404}  # 200 = the SPA shell for an unknown route
    assert client.get("/console/assets/app.js").text == "console.log(1)"  # real assets still served
