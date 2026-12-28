"""What the syncs did, in plain terms, and undoing it.

One entry per run that changed something: `in` (a source's changes came into Weaver) or `out`
(Weaver's changes went to a source). Runs that found nothing to do aren't listed.

**Undo** works on Weaver's contacts, and the next syncs carry the result everywhere:
- a contact that came in is deleted; one that was deleted is restored;
- a contact that was changed goes back to how it was, unless it changed again since (its own history
  still has every version).
What went *out* only repeats what already happened in Weaver, so there is nothing to undo there except
a deletion.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field

from app.core.storage import ContactStore, StaleWrite
from app.schemas.base import Schema
from app.schemas.contact import Contact, SyncRun, SyncRunItem
from app.services.editing import ContactEditService, Editor, NotEditable
from app.services.history import FieldChange, compare

_IN = {"created": "added", "updated": "updated", "tombstoned": "deleted", "failed": "failed"}
_OUT = {"create": "added", "update": "updated", "delete": "deleted"}


class SyncActivity(Schema):
    sync_run_id: str
    at: datetime
    source: str
    direction: Literal["in", "out"] = Field(description="`in`: from the source into Weaver. `out`: from Weaver to the source")
    added: int
    updated: int
    deleted: int
    conflicts: int
    stopped: bool = Field(description="Too many changes at once: nothing was applied and the job is paused")
    error: str | None = None


class SyncChange(Schema):
    item_id: str
    contact_id: str | None = None
    display_name: str | None = None
    action: Literal["added", "updated", "deleted", "failed"]
    changes: list[FieldChange] = Field(default_factory=list, description="What changed, for changes that came in")
    fields: list[str] = Field(default_factory=list, description="The fields sent, for changes that went out")
    note: str | None = None
    can_undo: bool = False
    undone_at: datetime | None = None


class SyncActivityDetail(SyncActivity):
    items: list[SyncChange]


class UndoRequest(Schema):
    item_ids: list[str] | None = Field(default=None, description="The changes to undo; all of the run's by default")


class UndoResult(Schema):
    undone: int
    skipped: int = Field(description="Changed again since, or already undone")


def summarize(run: SyncRun) -> SyncActivity:
    return SyncActivity(sync_run_id=run.sync_run_id, at=run.completed_at or run.started_at, source=run.source_system, direction="out" if run.direction == "export" else "in", added=run.records_created or 0, updated=run.records_updated or 0, deleted=run.records_tombstoned or 0, conflicts=run.records_conflicted or 0, stopped="circuit_breaker" in run.config, error=run.error_summary)


class SyncActivityService:
    def __init__(self, store: ContactStore, edits: ContactEditService) -> None:
        self.store = store
        self.edits = edits

    def list(self, *, limit: int = 50, before: datetime | None = None) -> list[SyncActivity]:
        return [summarize(run) for run in self.store.list_changing_runs(limit=limit, before=before)]

    def detail(self, sync_run_id: str) -> SyncActivityDetail:
        run, changes, _ = self._load(sync_run_id)
        return SyncActivityDetail(**summarize(run).model_dump(), items=changes)

    def undo(self, sync_run_id: str, item_ids: list[str] | None, editor: Editor) -> UndoResult:
        _, changes, items = self._load(sync_run_id)
        versions = self.store.versions_around_run(sync_run_id)
        wanted = set(item_ids) if item_ids is not None else None
        result = UndoResult(undone=0, skipped=0)
        for change in changes:
            if change.action == "failed" or (wanted is not None and change.item_id not in wanted):
                continue
            if not change.can_undo:
                result.skipped += 1
                continue
            try:
                if change.action == "added":
                    self.edits.delete(change.contact_id)
                elif change.action == "deleted":
                    self.edits.restore(change.contact_id, editor.actor)
                else:
                    before = _before(versions[change.contact_id], sync_run_id)
                    self.edits.restore_version(change.contact_id, before["version_id"], editor)
            except (LookupError, NotEditable, StaleWrite):  # changed in this very moment
                result.skipped += 1
                continue
            item = items[change.item_id]
            item.detail = {**item.detail, "undone_at": datetime.now(UTC).isoformat()}
            self.store.update_run_item(item)
            result.undone += 1
        return result

    def _load(self, sync_run_id: str) -> tuple[SyncRun, list[SyncChange], dict[str, SyncRunItem]]:
        run, items = self.store.get_sync_run(sync_run_id)
        if run is None:
            raise LookupError(sync_run_id)
        out = run.direction == "export"
        versions = {} if out else self.store.versions_around_run(sync_run_id)
        contacts = self.store.get_many([i.contact_id for i in items if i.contact_id], children=False)
        changes = [c for i in items if (c := self._change(run, i, out, contacts.get(i.contact_id or ""), versions.get(i.contact_id or "", []))) is not None]
        return run, changes, {i.item_id: i for i in items}

    def _change(self, run: SyncRun, item: SyncRunItem, out: bool, contact: Contact | None, versions: list[Any]) -> SyncChange | None:
        failed = item.status in ("failed", "conflict")
        action = "failed" if failed else "deleted" if item.detail.get("deleted_here") else _OUT.get(item.action) if out and item.status == "applied" else None if out else _IN.get(item.action)
        if action is None:
            return None
        detail = item.detail
        change = SyncChange(item_id=item.item_id, contact_id=item.contact_id, display_name=contact.display_name if contact else None, action=action, note=detail.get("error") or (detail.get("reason") if failed else None), undone_at=detail.get("undone_at"))
        if out and action == "updated":
            change.fields = detail.get("fields") or sorted(detail.get("body") or {}) or (["photos"] if detail.get("photo_sha") else [])
        if action == "deleted" and detail.get("review_id") and not out:
            change.note = "Waits for your answer under Reviews"
        if not out and action == "updated":
            here = [i for i, v in enumerate(versions) if v["sync_run_id"] == run.sync_run_id and v["action"] == "updated"]
            if here and here[0] > 0:
                change.changes = compare(versions[here[0] - 1]["snapshot_json"], versions[here[-1]]["snapshot_json"])
        if contact is None or change.undone_at or action == "failed":
            return change
        latest_is_ours = bool(versions) and versions[-1]["sync_run_id"] == run.sync_run_id
        if action == "deleted":
            change.can_undo = contact.retention_state == "deleted"
        elif not out and contact.retention_state == "active" and latest_is_ours:
            change.can_undo = action == "added" or bool(change.changes)
        return change


def _before(versions: list[Any], sync_run_id: str) -> Any:
    first = next(i for i, v in enumerate(versions) if v["sync_run_id"] == sync_run_id and v["action"] == "updated")
    return versions[first - 1]
