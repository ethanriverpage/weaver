"""Retake the README's console screenshots, in both themes, into docs/images.

Usage (build the console first; Chromium once: `uv run playwright install chromium`):
    uv run python scripts/screenshots.py

Uses a throwaway database with scripts/seed_demo.py's data plus the made-up people below. It never
opens your own database.
"""

from __future__ import annotations

import io
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "images"
PASSWORD = "screenshots-only-password"

SCRATCH = tempfile.TemporaryDirectory(prefix="weaver-screenshots-")
os.environ.update(
    WEAVER_ENV="test", WEAVER_DATABASE_URL=f"sqlite+pysqlite:///{Path(SCRATCH.name) / 'weaver.db'}", WEAVER_ADMIN_USERNAME="admin", WEAVER_ADMIN_PASSWORD=PASSWORD,
    WEAVER_SECRET_KEY="screenshots-only-" + "x" * 32, WEAVER_SCHEDULER="off", WEAVER_AUTO_MERGE="false", WEAVER_GRAPH_TRANSPORT="fake", WEAVER_GOOGLE_TRANSPORT="fake",
)  # fmt: skip
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import uvicorn  # noqa: E402
from PIL import Image  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from seed_demo import card, seed  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.container import build_services  # noqa: E402
from app.db.migrate import ensure_schema  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.activity import InteractionCreate  # noqa: E402
from app.services.editing import MANUAL  # noqa: E402
from app.services.relationships import AddRelationshipRequest  # noqa: E402

YOU = "Wren Calder"
PEOPLE = [
    (YOU, "Lantern & Finch", "work"), ("Theo Marchetti", "Kestrel Labs", "work"), ("Priya Raman", "Kestrel Labs", "work"), ("Silas Beaumont", "Tidewater Instruments", "work"),
    ("Imani Brooks", "Harbor Survey Co", "work"), ("Noor Haddad", "", "friends"), ("Felix Aldgate", "Alder Press", "friends"), ("Odette Calder", "", "family"), ("Jonas Calder", "", "family"),
    ("Tamsin Reeve", "Alder Press", "friends"), ("Kenji Morrow", "Northlight Studio", "friends"), ("Lucia Ferrante", "Northlight Studio", "work"), ("Elias Thorne", "Harbor Survey Co", "work"),
]  # fmt: skip
LINKS = [
    ("Odette Calder", "Jonas Calder", "spouse"), (YOU, "Odette Calder", "mother"), ("Theo Marchetti", "Priya Raman", "manager"), ("Juno Okafor", "Theo Marchetti", "colleague"),
    ("Silas Beaumont", "Rowan Ashby", "manager"), ("Imani Brooks", "Elias Thorne", "colleague"), ("Felix Aldgate", "Tamsin Reeve", "partner"), ("Kenji Morrow", "Lucia Ferrante", "friend"),
    ("Noor Haddad", "Kenji Morrow", "friend"), ("Rowan Ashby", "Imani Brooks", "friend"),
]  # fmt: skip
TOGETHER = [
    ("activity", "Coast walk", [YOU, "Noor Haddad", "Kenji Morrow", "Tamsin Reeve"], 5), ("meeting", "Atlas proofs", [YOU, "Felix Aldgate", "Lucia Ferrante"], 8),
    ("meeting", "Survey kickoff", [YOU, "Rowan Ashby", "Elias Thorne", "Silas Beaumont"], 12), ("activity", "Sunday dinner", [YOU, "Odette Calder", "Jonas Calder"], 15), ("call", "Sensor order", [YOU, "Priya Raman", "Juno Okafor"], 20),
]  # fmt: skip


def add_people(svc) -> None:
    cards = []
    for i, (name, org, tag) in enumerate(PEOPLE):
        first, last = name.split()
        day = datetime.now(UTC) + timedelta(days=3 + i * 9)
        birthday = f"BDAY:{1978 + i}-{day:%m-%d}\r\nEND:VCARD"
        cards.append(card(f"shot-{i}", name, f"{last};{first};;;", org, f"{first.lower()}@{last.lower()}.example", f"+1 404 555 01{20 + i}", tag).replace("END:VCARD", birthday))
    svc.apple_importer.import_text("".join(cards), label="Contacts.vcf")
    ids = {c.display_name: c.contact_id for c in svc.store.list()}
    for source, target, label in LINKS:
        svc.relationships.add(ids[source], AddRelationshipRequest(target_id=ids[target], label=label), MANUAL)
    for kind, title, names, days in TOGETHER:
        when = datetime.now(UTC) - timedelta(days=days)
        svc.activity.log_interaction(InteractionCreate(kind=kind, title=title, occurred_at=when), logged_by="admin", source="manual", contact_ids=[ids[n] for n in names])
    svc.store.set_setting("self_contact_id", ids[YOU])


def save(png: bytes, name: str) -> None:
    """A 256-color PNG: the console's flat colors survive it, at about a third of the size."""
    image = Image.open(io.BytesIO(png)).convert("RGB").quantize(256, dither=Image.Dither.NONE)
    image.save(OUT / name, optimize=True)
    print(f"{name}: {(OUT / name).stat().st_size // 1024} KB")


def main() -> None:
    settings = get_settings()
    ensure_schema(settings.database_url)
    svc = build_services(settings)
    seed(svc)
    add_people(svc)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(settings, svc), host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    shots = {"overview": "", "network": "/network", "reviews": "/reviews"}
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for theme in ("light", "dark"):
            page = browser.new_context(base_url=f"http://127.0.0.1:{port}", viewport={"width": 1280, "height": 800}, device_scale_factor=2, color_scheme=theme, reduced_motion="reduce").new_page()
            page.goto("/console")
            page.get_by_label("Username").fill("admin")
            page.get_by_label("Password").fill(PASSWORD)
            page.get_by_role("button", name="Sign in").click()
            page.get_by_role("heading", name="Overview", level=1).wait_for()
            for name, path in shots.items():
                page.goto(f"/console{path}")
                page.get_by_role("heading", level=1).wait_for()
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(600)
                save(page.screenshot(), f"{name}-{theme}.png")
        browser.close()
    server.should_exit = True


if __name__ == "__main__":
    main()
