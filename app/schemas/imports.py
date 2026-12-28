from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import Field

from app.schemas.base import Schema

ImportAction = Literal["created", "updated", "unchanged", "failed", "tombstoned"]


class ImportItem(Schema):
    index: int
    action: ImportAction
    source: str | None = None
    source_record_id: str | None = None
    contact_id: str | None = None
    display_name: str | None = None
    conflicts_opened: int = 0
    match_review_id: str | None = None  # set when the record looks like an existing contact
    error: str | None = None


class ImportReport(Schema):
    label: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    failed: int = 0
    tombstoned: int = 0
    possible_duplicates: int = 0
    auto_merged: int = Field(default=0, description="Possible duplicates merged right away because the names match too")
    items: list[ImportItem] = Field(default_factory=list)

    def add(self, item: ImportItem) -> ImportItem:
        self.items.append(item)
        setattr(self, item.action, getattr(self, item.action) + 1)
        if item.match_review_id:
            self.possible_duplicates += 1
        return item

    def finish(self) -> ImportReport:
        self.completed_at = datetime.now(UTC)
        return self

    @property
    def contact_ids(self) -> list[str]:
        return [item.contact_id for item in self.items if item.contact_id and item.action != "failed"]
