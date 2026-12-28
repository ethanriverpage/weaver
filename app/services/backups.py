"""Backups in the console and the full Weaver export.

**Backups.** `docker/backup.sh` writes nightly `pg_dump` files into the backup volume. Mounted
read-only into the app container at `WEAVER_BACKUP_DIR` (the compose file does this at `/backups`),
they can be listed and downloaded by an admin. Only `weaver-*.dump` files directly in that folder
are served; names are checked, never joined into a path as given.

**The Weaver export** (`GET /export/weaver`) is one JSON document with everything a vCard can't
carry: every contact as stored (hidden ones too, with provenance, keep in touch, archive state),
interactions, journal entries, reminders, relationship links, merge history, address books and
operator settings. It leaves out secrets: accounts, tokens, app passwords, webhook secrets.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import select

from app.core.activity_store import ActivityStore
from app.core.storage import ContactStore
from app.db.tables import operator_settings_table, relationship_links_table, reminders_table
from app.schemas.base import Schema

BACKUP_NAME = re.compile(r"^weaver-[0-9A-Za-z]+\.dump$")
EXPORT_FORMAT = "weaver-export"
EXPORT_VERSION = 1


class BackupFile(Schema):
    name: str
    size: int = Field(description="Bytes")
    modified_at: datetime


class BackupList(Schema):
    configured: bool = Field(description="Whether WEAVER_BACKUP_DIR is set and readable")
    directory: str | None = None
    files: list[BackupFile]


class BackupService:
    def __init__(self, store: ContactStore, directory: str | None) -> None:
        self.store = store
        self.directory = Path(directory) if directory else None

    def list(self) -> BackupList:
        if self.directory is None or not self.directory.is_dir():
            return BackupList(configured=False, directory=str(self.directory) if self.directory else None, files=[])
        files = []
        for path in self.directory.iterdir():
            if path.is_file() and BACKUP_NAME.match(path.name):
                stat = path.stat()
                files.append(BackupFile(name=path.name, size=stat.st_size, modified_at=datetime.fromtimestamp(stat.st_mtime, UTC)))
        files.sort(key=lambda f: f.name, reverse=True)  # the names carry the UTC time: newest first
        return BackupList(configured=True, directory=str(self.directory), files=files)

    def path(self, name: str) -> Path:
        """The file for a listed name, or LookupError. Never a path outside the backup folder."""
        if self.directory is None or not BACKUP_NAME.match(name):
            raise LookupError("No such backup")
        candidate = self.directory / name
        if not candidate.is_file() or candidate.resolve().parent != self.directory.resolve():
            raise LookupError("No such backup")
        return candidate

    # ------------------------------------------------------------------ the full export

    def export(self) -> dict[str, Any]:
        activity = ActivityStore(self.store)
        contacts = self.store.list(include_hidden=True)
        entries, _ = activity.list_entries()
        with self.store.engine.connect() as connection:
            reminders = [dict(r) for r in connection.execute(select(reminders_table).order_by(reminders_table.c.created_at)).mappings()]
            links = [dict(r) for r in connection.execute(select(relationship_links_table).order_by(relationship_links_table.c.created_at)).mappings()]
            settings = {r.name: r.value_json for r in connection.execute(select(operator_settings_table))}
        interactions = activity.list_interactions()
        return {
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "exported_at": datetime.now(UTC).isoformat(),
            "counts": {"contacts": len(contacts), "interactions": len(interactions), "journal": len(entries), "reminders": len(reminders), "relationship_links": len(links)},
            "contacts": [c.model_dump(mode="json") for c in contacts],
            "interactions": [i.model_dump(mode="json") for i in interactions],
            "journal": [e.model_dump(mode="json") for e in entries],
            "reminders": [_jsonable(r) for r in reminders],
            "relationship_links": [_jsonable(r) for r in links],
            "merge_events": [e.model_dump(mode="json") for e in self.store.list_merge_events()],
            "address_books": [b.model_dump(mode="json") for b in self.store.list_address_books()],
            "settings": settings,
        }


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}
