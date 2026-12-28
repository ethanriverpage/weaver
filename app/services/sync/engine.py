"""The two-way sync engine: everything about mirroring that doesn't depend on the remote system.

A **connector** (see `Connector`) knows one remote address book: how to pull its changes, read,
create, update and delete one record, and translate between its payloads and Weaver's canonical
contact. The engine does the rest, the same way for every connector:

**Import.** Each pulled record is either
- an *echo* of Weaver's own write (the connector recognizes its etag / changeKey): skipped;
- **owned** (imported, never written by Weaver): the ingest rule via `IngestService` (the record's own
  values are replaced; values other sources own raise conflicts);
- a **mirror** (Weaver created it or pushed to it): a three-way diff against the last payload
  Weaver saw. A field changed only remotely is taken; changed on both sides opens one conflict;
  list items and tags are added and removed one by one; notes edited on both sides keep both.
A record deleted remotely (or missing from a full pull) deletes the contact in Weaver, and so, by
the other connectors' next exports, everywhere. If the contact has another record in the same
address book (a duplicate, merged in Weaver), only the deleted one is forgotten.

**Export.** A plan per contact in the job's scope: `create`, `update` (only what changed, with
the record's etag), and `delete` for the records of a contact deleted in Weaver and for the extra
copies a merge left behind. A contact that only left the scope (untagged) still exists, so its copy
is deleted only after a `downstream_delete` review.
A contact with an open conflict or merge review waits. A plan is only written when the job is on; writing
skips contacts that changed since the plan (`stale`), and a 412 re-reads the record and merges it
instead of overwriting.

**On, or not yet.** A two-way job that hasn't been turned on (`apply` is false) reads, and only plans
its writes. It deletes nothing by itself either: a remote deletion opens a `tombstone` review. Nothing
is ever deleted that can't be put back: Weaver's contact is hidden, every version of it is kept (see
`app.core.history_store`), and a remote record is read once more just before it's deleted.

**Fan-out.** Weaver is the hub: every connector syncs with the canonical store, never with
another connector. A change from any source (or made in Weaver) bumps the contact's `sync_seq`;
each export only re-plans contacts changed since its last plan (`planned_seq` in the job state),
plus those its last run left undone (`carry`), so the next run of every *other* connector pushes
the change. The connector it came from isn't written back to: its base payload already holds the
change, so its diff is empty. A full re-plan runs on the first export, when the scope changes,
and once a day as a safety net.

**Storm protection.** A run writes at most `max_writes` records (the rest wait for the next
run). If an import or export would change more than `max_change_percent` of a connector's linked
records (and at least `MIN_BREAKER_CHANGES`), nothing is applied: the circuit breaker raises
`CircuitOpen`, the job is paused and a `sync_failure` review explains why. Resolving that review
with `allow_once` lets the next run through. The updates and deletes that run plans but doesn't
write (the job isn't on, or they're over `max_writes`) stay allowed: later exports don't count them
again (`allowed_changes` in the job state) while they're still planned exactly as they were. A
change that was written, dropped out of the plan or now reads differently is no longer covered.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.core.change_context import changing
from app.core.storage import ContactStore
from app.schemas.contact import (
    Conflict,
    Contact,
    Note,
    Provenance,
    ReviewQueueItem,
    SourceRecord,
    SyncJob,
    SyncRun,
    SyncRunItem,
    Tombstone,
)
from app.services.ingest import (
    SCALAR_FIELDS,
    IngestService,
    ParsedRecord,
    _conflict_value,
    content_hash,
    forget_suppressions,
    get_path,
    set_path,
)
from app.services.reviews import ReviewQueueService

logger = logging.getLogger("weaver.sync")

# List fields merged item by item in a mirror, and how one item is recognized on both sides.
MIRROR_LISTS = ("emails", "phones", "addresses", "urls", "relationships", "events", "im_handles", "custom_fields", "past_organizations")
MIN_BREAKER_CHANGES = 10
FULL_PLAN_EVERY = timedelta(hours=24)
WRITE_ACTIONS = ("create", "update", "delete")
DELETED = "deleted"  # chosen_action of a downstream_delete review whose question a delete made moot
RESTORED = "restored"  # chosen_action of a downstream_delete review closed by restoring the contact
KEPT_ONLY = "not_needed"  # chosen_action of a downstream_delete review about what is now the contact's one copy there


class PreconditionFailed(Exception):
    """The remote record changed since the etag Weaver sent."""


class Gone(Exception):
    """The remote record no longer exists."""


class Stale(Exception):
    """Something the plan relied on changed before it was applied."""


class CircuitOpen(RuntimeError):
    """A run would change too much at once; nothing was applied and the job should pause."""

    def __init__(self, message: str, *, direction: str, changes: int, linked: int, limit: int, sync_run_id: str | None = None) -> None:
        super().__init__(message)
        self.direction, self.changes, self.linked, self.limit, self.sync_run_id = direction, changes, linked, limit, sync_run_id


@dataclass(slots=True)
class RemoteItem:
    """One record as the remote has it now."""

    record_id: str
    payload: Any = None  # connector-native (a Graph JSON object, a vCard, …)
    etag: str | None = None
    change_key: str | None = None
    removed: bool = False
    extras: dict[str, Any] = field(default_factory=dict)  # connector data fetched alongside (a Graph photo)
    metadata: dict[str, Any] = field(default_factory=dict)  # to merge into the record's metadata after a write


@dataclass(slots=True)
class Pull:
    items: list[RemoteItem]
    state: dict[str, Any]  # the connector's cursor, saved on the job
    full: bool  # every record was listed, so linked records that are missing were deleted
    cursor_before: str | None = None
    listed_all: bool = True  # a full pull lists every record (Graph); False if the connector reports removals itself
    cursor_after: str | None = None
    expired: bool = False  # the remote forgot the cursor and this became a full pull


@dataclass(frozen=True, slots=True)
class Scope:
    all_contacts: bool = False
    tag: str | None = None

    def includes(self, contact: Contact) -> bool:
        if contact.retention_state != "active":
            return False
        return self.all_contacts or bool(self.tag and self.tag.casefold() in {t.casefold() for t in contact.tags})

    @property
    def signature(self) -> str:
        return "all" if self.all_contacts else f"tag:{(self.tag or '').casefold()}"


def fingerprint(item: SyncRunItem) -> str:
    """Identifies one planned write by what it would do to which record, not by when it was planned."""
    what = {k: v for k, v in item.detail.items() if k not in ("sync_seq", "etag", "reason", "note")}
    return hashlib.sha256(json.dumps([item.source_record_id, item.action, what], sort_keys=True, default=str).encode()).hexdigest()


def is_change(item: SyncRunItem) -> bool:
    """Whether a planned item changes a remote record that exists (what the circuit breaker counts)."""
    return item.action in ("update", "delete") and (item.status == "planned" or item.detail.get("reason") == "write_budget")


@dataclass(frozen=True, slots=True)
class Limits:
    max_writes: int = 500
    max_change_percent: int = 25

    def breaker_limit(self, linked: int) -> int:
        return max(MIN_BREAKER_CHANGES, linked * self.max_change_percent // 100)


class Connector(Protocol):
    """One remote address book (a mailbox folder, an iCloud book, a Google account, …)."""

    source: str  # the SourceRecord.source of its records
    system: str  # "Outlook", "iCloud": used in conflict reasons
    where: str  # "ethan@example.com's Outlook": used in review texts

    def namespace(self) -> dict[str, Any]:
        """Metadata stamped on this connector's records; a record belongs to it if it matches."""

    def review_scope(self) -> dict[str, Any]:
        """Keys that tie a review to this connector (e.g. the account id)."""

    def run_config(self) -> dict[str, Any]: ...

    def state_matches(self, state: dict[str, Any]) -> bool:
        """Whether a job's saved state belongs to this connector (the account may have changed)."""

    def pull(self, state: dict[str, Any]) -> Pull: ...

    def fetch(self, record_id: str) -> RemoteItem | None: ...

    def hydrate(self, item: RemoteItem) -> None:
        """Fetch what the pull didn't include (a photo); called only for records that will be read."""

    def is_echo(self, record: SourceRecord, item: RemoteItem) -> bool: ...

    def parse(self, item: RemoteItem, *, cursor: str | None = None) -> ParsedRecord: ...

    def parse_record(self, record: SourceRecord) -> Contact:
        """The fragment of the record's last-seen payload (the base of a three-way diff)."""

    def project(self, contact: Contact) -> Contact:
        """Weaver's contact as the remote would hold it: parse(serialize(contact))."""

    def prepare_owned(self, parsed: ParsedRecord, item: RemoteItem) -> None:
        """Add connector extras (a photo) to a record about to be ingested by the ingest rule."""

    def merge_extras(self, contact: Contact, record: SourceRecord, item: RemoteItem, metadata: dict[str, Any], now: datetime) -> bool:
        """Mirror merge of what isn't in the payload (a Graph photo). Returns whether it changed."""

    def plan_create(self, contact: Contact) -> dict[str, Any]: ...

    def plan_update(self, contact: Contact, record: SourceRecord) -> dict[str, Any] | None:
        """What to send to bring the record up to date, or None when it already is."""

    def check_fresh(self, contact: Contact, detail: dict[str, Any]) -> None:
        """Raise Stale if the plan no longer matches the contact (beyond its sync_seq)."""

    def create(self, contact: Contact, detail: dict[str, Any]) -> RemoteItem: ...

    def update(self, record: SourceRecord, detail: dict[str, Any]) -> RemoteItem:
        """Raise PreconditionFailed on an etag mismatch, Gone if the record no longer exists."""

    def delete(self, record: SourceRecord) -> None: ...

    def raw(self, item: RemoteItem) -> str:
        """The payload as stored on the source record."""


def automatic(job: SyncJob) -> bool:
    """Whether the job is one you turned on: it writes and deletes by itself. An import writes nothing
    remotely, so there is nothing to turn on."""
    return job.direction == "import" or bool(job.config.get("apply"))


class SyncEngine:
    def __init__(self, store: ContactStore, ingest: IngestService, reviews: ReviewQueueService, *, clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.ingest = ingest
        self.reviews = reviews
        self.clock = clock or (lambda: datetime.now(UTC))
        self.after_import: Callable[[], object] | None = None  # auto-merge, before this job's export

    # ------------------------------------------------------------------ import

    def run_import(self, job: SyncJob, connector: Connector, limits: Limits = Limits()) -> SyncRun:
        state = job.state if connector.state_matches(job.state) else {}
        pull = connector.pull(state)
        run = SyncRun(source_system=getattr(connector, "run_source", connector.source), direction="import", started_at=self.clock(), status="running", cursor=pull.cursor_before, config={"job_id": job.job_id, **connector.run_config(), "full": pull.full, "automatic": automatic(job)})
        if pull.expired:
            run.config["delta_expired"] = True
        linked = self.linked(connector)
        seen = {item.record_id for item in pull.items}
        missing = set(linked) - seen if pull.full and pull.listed_all else set()
        waiting = self.waiting_deletions(connector) if automatic(job) else []
        self._check_import_breaker(job, run, connector, pull, linked, missing, limits, waiting=len(waiting))

        with changing(origin="sync", actor=None, source=connector.source, sync_run_id=run.sync_run_id):
            items = self._import_items(run, connector, pull, missing)
            items += self._settle_deletions(run, connector)

        job.state = {**job.state, **pull.state}
        self.reviews.ensure_conflict_reviews()
        run.delta_token = pull.cursor_after
        run.records_seen = len(pull.items)
        run.records_created = sum(i.action == "created" for i in items)
        run.records_updated = sum(i.action == "updated" for i in items)
        run.records_conflicted = sum(i.detail.get("conflicts", 0) for i in items)
        run.records_tombstoned = sum(i.action == "tombstoned" for i in items)
        failed = [i for i in items if i.status == "failed"]
        run.error_summary = "; ".join(f"{i.source_record_id}: {i.detail['error']}" for i in failed[:5]) or None
        run.status = "completed"
        run.completed_at = self.clock()
        self.store.upsert_sync_run(run, items)
        if self.after_import is not None and run.records_created:
            self.after_import()
        return run

    def _import_items(self, run: SyncRun, connector: Connector, pull: Pull, missing: set[str]) -> list[SyncRunItem]:
        items: list[SyncRunItem] = []
        for remote in pull.items:
            try:
                if remote.removed:
                    action, contact_id, detail = self.removed(connector, remote.record_id, f"deleted in {connector.where}", run)
                else:
                    action, contact_id, detail = self.import_item(connector, remote, pull.cursor_after)
                items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=remote.record_id, contact_id=contact_id, status="completed", action=action, detail=detail))
            except Exception as exc:  # one bad record doesn't stop the rest
                logger.exception("sync_import_item_failed source=%s id=%s", connector.source, remote.record_id)
                items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=remote.record_id, status="failed", action="failed", detail={"error": f"{type(exc).__name__}: {exc}"}))
        for record_id in sorted(missing):
            action, contact_id, detail = self.removed(connector, record_id, f"missing from a full sync of {connector.where}", run)
            items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=record_id, contact_id=contact_id, status="completed", action=action, detail=detail))
        return items

    def _check_import_breaker(self, job: SyncJob, run: SyncRun, connector: Connector, pull: Pull, linked: dict[str, str], missing: set[str], limits: Limits, *, waiting: int = 0) -> None:
        if not linked:
            return  # a first import only adds
        changed = len(missing) + waiting
        for remote in pull.items:
            if remote.record_id not in linked:
                continue
            if remote.removed:
                changed += 1
                continue
            contact = self.store.get(linked[remote.record_id])
            record = _record(contact, connector.source, remote.record_id)
            if record is None or not (connector.is_echo(record, remote) or self._restamped(connector, record, remote)):
                changed += 1
        self._breaker(job, run, "import", changed, len(linked), limits, f"{changed} of the {len(linked)} records linked to {connector.where} changed or disappeared since the last run")

    @staticmethod
    def _restamped(connector: Connector, record: SourceRecord, remote: RemoteItem) -> bool:
        """The remote gave the record a new version stamp but nothing in it changed (connectors that can
        tell define `same_content`). It is still imported, to learn the stamp. In doubt, it's a change."""
        same_content = getattr(connector, "same_content", None)
        if same_content is None:
            return False
        try:
            return same_content(record, remote)
        except Exception:
            logger.exception("sync_same_content_failed source=%s id=%s", connector.source, remote.record_id)
            return False

    def _breaker(self, job: SyncJob, run: SyncRun, direction: str, changes: int, linked: int, limits: Limits, what: str) -> None:
        limit = limits.breaker_limit(linked)
        if changes <= limit or job.state.get("allow_mass_change"):
            return
        message = f"Circuit breaker: {what}, more than the {limits.max_change_percent}% allowed ({limit}). Nothing was applied and the job is paused."
        run.status = "failed"
        run.error_summary = message
        run.records_seen = changes
        run.config = {**run.config, "circuit_breaker": {"changes": changes, "linked": linked, "limit": limit}}
        run.completed_at = self.clock()
        self.store.upsert_sync_run(run, [])
        raise CircuitOpen(message, direction=direction, changes=changes, linked=linked, limit=limit, sync_run_id=run.sync_run_id)

    def import_item(self, connector: Connector, remote: RemoteItem, cursor: str | None) -> tuple[str, str | None, dict]:
        contact = self.contact_for(connector.source, remote.record_id)
        record = _record(contact, connector.source, remote.record_id)
        if record is not None and connector.is_echo(record, remote):
            return "unchanged", contact.contact_id if contact else None, {"reason": "weaver_write"}  # our own change coming back
        connector.hydrate(remote)
        parsed = connector.parse(remote, cursor=cursor)
        if contact is not None and record is not None and record.metadata.get("mirror"):
            parsed.record.metadata = {**record.metadata, **parsed.record.metadata, **connector.namespace()}
            changed, opened = self.merge_mirror(connector, contact, record, parsed, remote)
            return ("updated" if changed else "unchanged"), contact.contact_id, {"conflicts": opened, "mirror": True}
        parsed.record.metadata.update(connector.namespace())
        connector.prepare_owned(parsed, remote)
        item = self.ingest.ingest(parsed)
        return item.action, item.contact_id, {"conflicts": item.conflicts_opened, "match_review_id": item.match_review_id}

    def merge_mirror(self, connector: Connector, contact: Contact, record: SourceRecord, parsed: ParsedRecord, remote: RemoteItem) -> tuple[bool, int]:
        """Three-way merge of a remote change into a contact Weaver mirrors (see module docs)."""
        source, record_id = connector.source, record.source_record_id
        now = self.clock()
        base = connector.parse_record(record)
        new = parsed.fragment
        mine = connector.project(contact)
        changed, opened = False, 0
        widened: list[Conflict] = []

        # Apple's apps keep only what they know: a card saved on a phone may come back without the
        # GENDER and X-WEAVER-* lines Weaver wrote. Dropping all of them at once is that, not an edit.
        dropped = getattr(connector, "vcard", False) and not carries_profile_lines(new)
        for path in SCALAR_FIELDS:
            if dropped and path in VCARD_ONLY_SCALARS:
                continue
            b, n, m = get_path(base, path), get_path(new, path), get_path(mine, path)
            if n == b or n == m:
                continue
            if m == b:  # only the remote changed it
                set_path(contact, path, n)
                if path in new.field_provenance:
                    contact.field_provenance[path] = new.field_provenance[path]
                else:
                    contact.field_provenance.pop(path, None)
                changed = True
                continue
            values = [_conflict_value(get_path(contact, path)), _conflict_value(n)]
            if any(c.field == path and c.values == values for c in contact.conflicts):
                continue
            current = next((c for c in contact.conflicts if c.field == path and c.status == "open"), None)
            if current is not None:  # another remote disagrees too: one conflict per field, with every value
                if values[1] not in current.values:
                    current.values.append(values[1])
                    current.value_sources.append(new.field_provenance.get(path))
                    current.reason = f"{current.reason}; also changed in {connector.system} ({record.metadata.get('account_id')})"
                    widened.append(current)
                continue
            owner = contact.field_provenance.get(path)
            contact.conflicts.append(Conflict(field=path, values=values, value_sources=[owner, new.field_provenance.get(path)], reason=f"Changed in both Weaver and {connector.system} ({record.metadata.get('account_id')})", winner_source=owner.source if owner else None))
            opened += 1

        for name in MIRROR_LISTS:
            if dropped and name in VCARD_ONLY_LISTS:
                continue
            old = {item_key(name, i) for i in getattr(base, name)}
            incoming = {item_key(name, i): i for i in getattr(new, name)}
            removed, added = old - incoming.keys(), [k for k in incoming if k not in old]
            if not removed and not added:
                continue
            items = [i for i in getattr(contact, name) if item_key(name, i) not in removed]
            present = {item_key(name, i) for i in items}
            items += [incoming[k] for k in added if k not in present]
            setattr(contact, name, items)
            changed = True

        b_notes, n_notes, m_notes = notes_text(base), notes_text(new), notes_text(mine)
        if n_notes != b_notes and n_notes != m_notes:
            note_prov = next((n.provenance for n in new.notes if n.provenance), None) or Provenance(source=source, source_record_id=record_id, source_field="notes", imported_at=now)
            if m_notes == b_notes:
                contact.notes = [Note(value=n_notes, provenance=note_prov)] if n_notes else []
            elif n_notes:  # both edited the notes: keep Weaver's and add the remote's beside them
                contact.notes.append(Note(value=n_notes, provenance=note_prov))
            changed = True

        old_tags, new_tags = {t.casefold() for t in base.tags}, {t.casefold(): t for t in new.tags}
        if old_tags != new_tags.keys():
            kept = [t for t in contact.tags if t.casefold() not in old_tags - new_tags.keys()]
            have = {t.casefold() for t in kept}
            contact.tags = kept + [t for k, t in new_tags.items() if k not in old_tags and k not in have]
            changed = True

        metadata = dict(parsed.record.metadata)
        changed = connector.merge_extras(contact, record, remote, metadata, now) or changed

        parsed.record.metadata = metadata
        contact.source_records = [r for r in contact.source_records if r.source_record_id != record_id or r.source != source] + [parsed.record]
        contact.raw_fields = [f for f in contact.raw_fields if (f.source, f.source_record_id) != (source, record_id)] + list(new.raw_fields)
        contact.tombstones = [t for t in contact.tombstones if not (t.source == source and t.source_record_id == record_id)]
        forget_suppressions(contact, source, record_id)  # the base payload covers what was edited by hand
        if changed or opened or widened:  # a new version stamp alone isn't an edit (and mustn't block undoing a merge)
            contact.updated_at = now
        self.store.record_revision(source, record_id, content_hash(parsed.raw_payload), parsed.raw_payload, now)
        self.store.upsert(contact)
        for conflict in widened:  # keep an existing review in step with the conflict's values
            for review in self.store.list_reviews("open", related_conflict_id=conflict.conflict_id):
                review.payload = {**review.payload, "values": conflict.values}
                review.reason = f"{contact.display_name or 'A contact'}: {conflict.reason}"
                self.store.upsert_review(review)
        return changed, opened

    def removed(self, connector: Connector, record_id: str, why: str, run: SyncRun) -> tuple[str, str | None, dict]:
        contact = self.contact_for(connector.source, record_id)
        if contact is None:
            return "ignored", None, {"reason": "not_linked"}
        if any(t.source == connector.source and t.source_record_id == record_id for t in contact.tombstones):
            return "unchanged", contact.contact_id, {"reason": "already_tombstoned"}
        if run.config.get("automatic"):
            return self._delete_here(connector, contact, record_id, why)
        self.store.mark_tombstone(contact.contact_id, Tombstone(source=connector.source, source_record_id=record_id, source_deleted_at=self.clock(), source_deleted_by_sync_run=run.sync_run_id, weaver_retention_state="tombstoned"))
        review = self.reviews.enqueue(review_type="tombstone", reason=f"{contact.display_name or 'A contact'} was {why}", related_contact_ids=[contact.contact_id], related_sync_run_id=run.sync_run_id, payload={"source": connector.source, "source_record_id": record_id, **connector.review_scope()})
        return "tombstoned", contact.contact_id, {"review_id": review.review_id}

    def waiting_deletions(self, connector: Connector) -> list[tuple[ReviewQueueItem, Contact, str]]:
        """Deletions there that were left as a question, from before the job was turned on."""
        out = []
        for review in self.store.list_reviews("open"):
            payload = review.payload
            record_id = payload.get("source_record_id")
            if review.review_type != "tombstone" or payload.get("source") != connector.source or any(payload.get(k) != v for k, v in connector.review_scope().items()):
                continue
            contact = self.contact_for(connector.source, record_id)
            if contact is not None and any((t.source, t.source_record_id) == (connector.source, record_id) for t in contact.tombstones):
                out.append((review, contact, record_id))
        return out

    def _settle_deletions(self, run: SyncRun, connector: Connector) -> list[SyncRunItem]:
        """The job is on now, so those deletions happen."""
        if not run.config.get("automatic"):
            return []
        items = []
        for review, contact, record_id in self.waiting_deletions(connector):
            contact.tombstones = [t for t in contact.tombstones if (t.source, t.source_record_id) != (connector.source, record_id)]
            action, contact_id, detail = self._delete_here(connector, contact, record_id, f"deleted in {connector.where}")
            self.reviews.resolve(review.review_id, "resolved", "weaver", chosen_action=DELETED, resolution_note="Deleted by the sync; the contact can be restored")
            items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=record_id, contact_id=contact_id, status="completed", action=action, detail=detail))
        return items

    def _delete_here(self, connector: Connector, contact: Contact, record_id: str, why: str) -> tuple[str, str | None, dict]:
        """A remote record is gone: forget it, and delete its contact unless that has another record there."""
        contact.source_records = [r for r in contact.source_records if (r.source, r.source_record_id) != (connector.source, record_id)]
        contact.raw_fields = [f for f in contact.raw_fields if (f.source, f.source_record_id) != (connector.source, record_id)]
        if contact.retention_state != "active" or self.records(contact, connector):
            self.store.upsert(contact)
            return "copy_removed", contact.contact_id, {"why": why}
        contact.retention_state = "deleted"
        contact.updated_at = self.clock()
        self.store.upsert(contact)
        return "tombstoned", contact.contact_id, {"why": why}

    # ------------------------------------------------------------------ export

    def run_export(self, job: SyncJob, connector: Connector, scope: Scope, *, apply: bool, limits: Limits = Limits(), run_config: dict[str, Any] | None = None) -> SyncRun:
        run = SyncRun(source_system=getattr(connector, "run_source", connector.source), direction="export", started_at=self.clock(), status="running", config={"job_id": job.job_id, **connector.run_config(), **(run_config or {}), "apply": apply, "automatic": apply})
        items, planned = self.plan(run, job, connector, scope, limits)
        # Fingerprinted before `execute`, which adds results to the items' details.
        writes = [(i, fingerprint(i)) for i in items if is_change(i)]
        allowed = set(job.state.get("allowed_changes", []))
        changes = sum(f not in allowed for _, f in writes)
        linked = len(self.linked(connector))
        if linked and apply:  # a job that isn't on writes nothing, so there is nothing to stop
            besides = f" (besides {len(writes) - changes} already allowed)" if changes < len(writes) else ""
            self._breaker(job, run, "export", changes, linked, limits, f"this run would update or delete {changes} of the {linked} records in {connector.where}{besides}")
        if job.state.get("allow_mass_change"):
            allowed = {f for _, f in writes}
        # What the plan held, for the console's list of runs (which doesn't load the items).
        run.config = {**run.config, "planned": sum(i.status == "planned" for i in items), "deferred": sum(i.detail.get("reason") == "write_budget" for i in items)}
        if apply:
            self.execute(run, items, connector)
        still_allowed = sorted(f for item, f in writes if f in allowed and item.status != "applied")
        job.state = {**job.state, **planned, "carry": sorted({i.contact_id for i in items if i.contact_id and i.status != "applied"}), "allowed_changes": still_allowed}
        run.records_seen = len(items)
        run.status = "completed"
        run.completed_at = self.clock()
        failed = [i for i in items if i.status == "failed"]
        run.error_summary = "; ".join(f"{i.source_record_id}: {i.detail.get('error')}" for i in failed[:5]) or None
        self.store.upsert_sync_run(run, items)
        return run

    def plan(self, run: SyncRun, job: SyncJob, connector: Connector, scope: Scope, limits: Limits = Limits(), *, preview: bool = False) -> tuple[list[SyncRunItem], dict[str, Any]]:
        """The export plan, and the job state that records it. `preview` opens no reviews."""
        now = self.clock()
        seq = self.store.current_seq()  # read first: anything written during the plan is picked up next time
        state = job.state
        last_full = _parse_time(state.get("full_plan_at"))
        # The preview before turning a job on covers every contact, like the run that follows it.
        full = (preview and not automatic(job)) or state.get("planned_seq") is None or state.get("scope") != scope.signature or last_full is None or now - last_full >= FULL_PLAN_EVERY
        if full:
            candidates = self.store.list()
            active = {c.contact_id for c in candidates}
            for contact_id in sorted(set(self.linked(connector).values()) - active):  # hidden contacts still linked remotely
                if (contact := self.store.get(contact_id)) is not None:
                    candidates.append(contact)
        else:
            by_id = {c.contact_id: c for c in self.store.list_changed_since(int(state["planned_seq"]))}
            for contact_id in state.get("carry", []):
                if contact_id not in by_id and (contact := self.store.get(contact_id)) is not None:
                    by_id[contact_id] = contact
            candidates = list(by_id.values())
        run.config = {**run.config, "full_plan": full, "candidates": len(candidates)}
        # A possible duplicate waits for its merge review: creating it remotely now would put the same
        # person there twice (the remote copy is usually the other side of the review).
        open_deletes = [] if preview else [r for r in self.store.list_reviews("open") if r.review_type == "downstream_delete"]
        undecided = {cid for r in self.store.list_reviews("open") if r.review_type == "merge" for cid in r.related_contact_ids}
        items: list[SyncRunItem] = []

        def add(op: str, contact: Contact, record_id: str | None, status: str = "planned", **detail: Any) -> None:
            items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=record_id or contact.contact_id, contact_id=contact.contact_id, status=status, action=op, detail={"sync_seq": contact.sync_seq, **detail} if status == "planned" else detail))

        for contact in candidates:
            records = self.records(contact, connector)
            if not scope.includes(contact):
                gone = {t.source_record_id for t in contact.tombstones if t.source == connector.source}
                for record in records:
                    if contact.retention_state == "active":
                        if record.metadata.get("mirror"):
                            self.plan_delete(items, run, connector, contact, record, "no longer in this job's scope in Weaver", ask=True, preview=preview)
                    elif record.source_record_id not in gone:
                        self.plan_delete(items, run, connector, contact, record, "deleted in Weaver" if contact.retention_state == "deleted" else "merged into another contact in Weaver")
                continue
            if any(t.source == connector.source and t.source_record_id in {r.source_record_id for r in records} for t in contact.tombstones):
                continue  # deleted remotely: wait for the tombstone review, never recreate it
            first = records[0].source_record_id if records else None
            for review in open_deletes:  # it asked about a spare copy, or a contact out of scope: neither any more
                if first and self._review_matches(review, connector, first):
                    self.reviews.resolve(review.review_id, "resolved", "weaver", chosen_action=KEPT_ONLY, resolution_note="This is the contact's copy there now, so it stays")
            if any(c.status == "open" for c in contact.conflicts):
                add("blocked_by_conflict", contact, first, status="skipped")
                continue
            if contact.contact_id in undecided:
                add("blocked_by_merge_review", contact, first, status="skipped")
                continue
            if not records:
                add("create", contact, None, **connector.plan_create(contact))
                continue
            detail = connector.plan_update(contact, records[0])
            if detail is not None:
                add("update", contact, first, **detail)
            for extra in records[1:]:  # the same person twice remotely (after a merge in Weaver)
                self.plan_delete(items, run, connector, contact, extra, "merged into another contact in Weaver")

        if preview:
            for _, contact, record_id in self.waiting_deletions(connector):
                if any(r.source_record_id != record_id for r in self.records(contact, connector)):
                    continue  # another copy is still there: the contact stays
                items.append(SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=record_id, contact_id=contact.contact_id, status="waiting", action="delete_here", detail={"reason": f"deleted in {connector.where}"}))

        budget = limits.max_writes
        for item in items:
            if item.status == "planned" and item.action in WRITE_ACTIONS:
                if budget <= 0:
                    item.status, item.detail = "skipped", {**item.detail, "reason": "write_budget", "note": f"over this run's limit of {limits.max_writes} writes; the next run takes it"}
                else:
                    budget -= 1
        planned = {"planned_seq": seq, "scope": scope.signature, "full_plan_at": (now if full else last_full).isoformat()}
        return items, planned

    def plan_delete(self, items: list[SyncRunItem], run: SyncRun, connector: Connector, contact: Contact, record: SourceRecord, why: str, *, ask: bool = False, preview: bool = False) -> None:
        """Plan deleting a remote record. `ask`: only once a review says so. Without it, only an
        earlier answer to keep the record stops it."""
        record_id = record.source_record_id
        # A review closed because the contact was restored, or deleted anyway, answers nothing later.
        reviews = [r for r in self.store.list_reviews() if r.review_type == "downstream_delete" and r.chosen_action not in (RESTORED, DELETED, KEPT_ONLY) and self._review_matches(r, connector, record_id)]
        decided = next((r for r in reviews if r.state != "open"), None)
        detail = {"sync_seq": contact.sync_seq, "etag": record.etag}
        item = lambda status, action, **extra: SyncRunItem(sync_run_id=run.sync_run_id, source_record_id=record_id, contact_id=contact.contact_id, status=status, action=action, detail={**detail, **extra})  # noqa: E731
        if not ask and decided is None:
            items.append(item("planned", "delete", why=why))
        elif decided is None and not reviews:
            if preview:
                items.append(item("skipped", "delete_needs_review"))
                return
            review = self.reviews.enqueue(review_type="downstream_delete", reason=f"{contact.display_name or 'A contact'} was {why}: delete it from {connector.where} too?", related_contact_ids=[contact.contact_id], related_sync_run_id=run.sync_run_id, payload={"source": connector.source, "record_id": record_id, "contact_id": contact.contact_id, **connector.review_scope()})
            items.append(item("skipped", "delete_needs_review", review_id=review.review_id))
        elif decided is None:
            items.append(item("skipped", "delete_needs_review", review_id=reviews[0].review_id))
        elif decided.state == "resolved" and decided.chosen_action == "delete":
            items.append(item("planned", "delete", review_id=decided.review_id))
        # otherwise the operator chose to keep it remotely: leave it alone

    @staticmethod
    def _review_matches(review, connector: Connector, record_id: str) -> bool:
        payload = review.payload
        if (payload.get("record_id") or payload.get("graph_id")) != record_id:
            return False
        if payload.get("source", connector.source) != connector.source:
            return False
        return all(payload.get(k) == v for k, v in connector.review_scope().items())

    def execute(self, run: SyncRun, items: list[SyncRunItem], connector: Connector) -> None:
        for item in items:
            if item.status != "planned":
                continue
            try:
                with changing(origin="sync", actor=None, source=connector.source, sync_run_id=run.sync_run_id):
                    item.status, extra = self._apply_item(run, item, connector)
                item.detail = {**item.detail, **extra}
            except Exception as exc:
                logger.exception("sync_export_item_failed source=%s contact_id=%s", connector.source, item.contact_id)
                item.status = "failed"
                item.detail = {**item.detail, "error": f"{type(exc).__name__}: {exc}"}
        self.reviews.ensure_conflict_reviews()
        run.records_created = sum(i.action == "create" and i.status == "applied" for i in items)
        run.records_updated = sum(i.action == "update" and i.status == "applied" for i in items)
        run.records_conflicted = sum(i.status == "conflict" for i in items)
        run.records_tombstoned = sum((i.action == "delete" and i.status == "applied") or bool(i.detail.get("deleted_here")) for i in items)

    def _apply_item(self, run: SyncRun, item: SyncRunItem, connector: Connector) -> tuple[str, dict]:
        contact = self.store.get(item.contact_id) if item.contact_id else None
        if contact is None:
            return "stale", {"reason": "contact_missing"}
        source = connector.source
        if item.action == "delete":
            record = _record(contact, source, item.source_record_id) or SourceRecord(source=source, source_record_id=item.source_record_id, raw_payload="", imported_at=self.clock(), etag=item.detail.get("etag"))
            unsaved = self._save_before_delete(connector, record)
            if unsaved is not None:
                return unsaved
            connector.delete(record)
            for review in self.store.list_reviews("open"):
                if review.review_type == "downstream_delete" and self._review_matches(review, connector, item.source_record_id):
                    self.reviews.resolve(review.review_id, "resolved", "weaver", chosen_action=DELETED, resolution_note="Deleted by the sync; the contact's history has a copy")
            contact.source_records = [r for r in contact.source_records if not (r.source == source and r.source_record_id == item.source_record_id)]
            contact.raw_fields = [f for f in contact.raw_fields if (f.source, f.source_record_id) != (source, item.source_record_id)]
            self.store.upsert(contact)
            return "applied", {}
        if contact.sync_seq != item.detail.get("sync_seq"):
            return "stale", {"reason": "contact changed since the plan; the next run plans it again"}
        try:
            connector.check_fresh(contact, item.detail)
        except Stale as exc:
            return "stale", {"reason": str(exc)}

        if item.action == "create":
            remote = connector.create(contact, item.detail)
            record = _record(contact, source, remote.record_id)
            if record is None:
                record = SourceRecord(source=source, source_record_id=remote.record_id, raw_payload="{}", imported_at=self.clock())
                contact.source_records.append(record)
            # A record with this key may already exist (a card imported from a file keeps its UID).
            record.metadata = {**record.metadata, **connector.namespace(), "mirror": True}
        else:
            record = _record(contact, source, item.source_record_id)
            if record is None:
                return "stale", {"reason": "record_missing"}
            try:
                remote = connector.update(record, item.detail)
            except PreconditionFailed:
                current = connector.fetch(record.source_record_id)
                if current is None:
                    return self._gone(connector, record, run)
                action, _, detail = self.import_item(connector, current, None)
                return "conflict", {"reason": f"changed in {connector.system} since Weaver last read it; merged, will push again next run", "merged": action, "conflicts": detail.get("conflicts", 0)}
            except Gone:
                return self._gone(connector, record, run)
            record.metadata["mirror"] = True
        record.metadata.update(remote.metadata)
        raw = connector.raw(remote)
        record.raw_payload, record.etag, record.change_key, record.imported_at = raw, remote.etag, remote.change_key, self.clock()
        forget_suppressions(contact, source, record.source_record_id)  # it's a mirror now: its payload is Weaver's
        self.store.record_revision(source, record.source_record_id, content_hash(raw), raw, record.imported_at)
        self.store.upsert(contact)
        return "applied", {"record_id": remote.record_id}

    def _gone(self, connector: Connector, record: SourceRecord, run: SyncRun) -> tuple[str, dict]:
        """An update found its record deleted. A few of those are deletions the import hasn't reported;
        many at once look like a remote that lost its contacts, so they wait for a full listing."""
        count = run.config["gone"] = run.config.get("gone", 0) + 1
        if count > MIN_BREAKER_CHANGES or connector.fetch(record.source_record_id) is not None:
            return "failed", {"error": f"{connector.system} says this contact doesn't exist; left alone"}
        action, _, _ = self.removed(connector, record.source_record_id, f"deleted in {connector.where}", run)
        return "skipped", {"reason": f"deleted in {connector.system}", "deleted_here": action == "tombstoned"}

    def _save_before_delete(self, connector: Connector, record: SourceRecord) -> tuple[str, dict] | None:
        """Weaver deletes only what it has a copy of. If the remote record changed since Weaver last
        read it, it's read into the contact's history instead, and the next run deletes it."""
        source, record_id = connector.source, record.source_record_id
        current = connector.fetch(record_id)
        if current is None:
            return None  # already gone
        if not record.raw_payload:  # no longer linked to the contact: keep the payload itself
            raw = connector.raw(current)
            self.store.record_revision(source, record_id, content_hash(raw), raw, self.clock())
            record.etag, record.change_key = current.etag, current.change_key
            return None
        if not (connector.is_echo(record, current) or self._restamped(connector, record, current)):
            action, _, _ = self.import_item(connector, current, None)
            return "conflict", {"reason": f"changed in {connector.system} since Weaver last read it; saved, and the next run deletes it", "merged": action}
        record.etag, record.change_key = current.etag, current.change_key
        self.store.record_revision(source, record_id, content_hash(record.raw_payload), record.raw_payload, self.clock())
        return None

    # ------------------------------------------------------------------ helpers

    def contact_for(self, source: str, record_id: str) -> Contact | None:
        contact_id = self.store.find_contact_id_by_source(source, record_id)
        return self.store.get(contact_id) if contact_id else None

    @staticmethod
    def records(contact: Contact, connector: Connector) -> list[SourceRecord]:
        namespace = connector.namespace()
        return [r for r in contact.source_records if r.source == connector.source and all(r.metadata.get(k, _DEFAULTS.get(k)) == v for k, v in namespace.items())]

    def linked(self, connector: Connector) -> dict[str, str]:
        """record id -> contact id for every record of this connector (without loading contacts)."""
        namespace = connector.namespace()
        return {record_id: contact_id for contact_id, record_id, metadata in self.store.list_source_records(connector.source) if all(metadata.get(k, _DEFAULTS.get(k)) == v for k, v in namespace.items())}


_DEFAULTS = {"folder": "default"}


def _record(contact: Contact | None, source: str, record_id: str) -> SourceRecord | None:
    return next((r for r in contact.source_records if r.source == source and r.source_record_id == record_id), None) if contact else None


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# Profile fields a vCard holds only in lines Apple's apps don't know (GENDER, X-WEAVER-*).
VCARD_ONLY_SCALARS = ("gender", "deceased", "how_we_met", "food_preferences")
VCARD_ONLY_LISTS = ("custom_fields", "past_organizations")


def carries_profile_lines(fragment: Contact) -> bool:
    """Whether a parsed card has any of the lines the profile fields are written as."""
    return any(f.name.upper() == "GENDER" or f.name.upper().startswith("X-WEAVER-") for f in fragment.raw_fields)


def notes_text(contact: Contact) -> str:
    return "\n\n".join(n.value for n in contact.notes).replace("\r\n", "\n").strip()


def item_key(name: str, item: Any) -> Any:
    """How one list item is recognized on both sides (labels a remote can't hold are ignored)."""
    value = (getattr(item, "value", "") or "").strip()
    if name == "emails" or name == "im_handles":
        return value.lower()
    if name == "phones":
        return re.sub(r"[^\d+]", "", value)
    if name == "addresses":
        street = "\n".join(p for p in (item.po_box, item.extended, item.street) if p)
        return tuple((p or "").replace("\r\n", "\n").strip().lower() for p in (street, item.city, item.region, item.postal_code, item.country))
    if name == "relationships":
        return ((item.label or "").lower(), value.lower())
    if name == "events":
        return (item.kind, value)
    if name == "custom_fields":
        return (item.key.strip().lower(), value)
    if name == "past_organizations":
        return tuple((getattr(item, part) or "").strip().lower() for part in ("company", "title", "department", "start", "end"))
    return value


SIGNATURE_DROP = {"provenance", "also_from", "artifacts", "params", "size_bytes", "width", "height", "mime_type"}


SIGNED_FIELDS = ("display_name", "name", "organization", "emails", "phones", "addresses", "urls", "relationships", "events", "notes", "photos", "tags", "nickname", "kind", "social_profiles", "im_handles", "pronouns", "addressing_grammar", "gender", "deceased", "how_we_met", "food_preferences", "custom_fields", "past_organizations")


def content_signature(fragment: Contact, fields: tuple[str, ...] = SIGNED_FIELDS) -> str:
    """What a remote that stores whole records (a vCard) holds of a contact, for "is there anything to
    push?": every synced value and label, without provenance or Weaver-only data."""
    data = fragment.model_dump(mode="json", include=set(fields))
    if "tags" in data:
        data["tags"] = sorted(t.casefold() for t in data["tags"])

    def strip(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: strip(v) for k, v in sorted(value.items()) if k not in SIGNATURE_DROP}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    return json.dumps(strip(data), sort_keys=True, ensure_ascii=False)


def resolve_scope(store: ContactStore, cfg: Any) -> Scope:
    """A job config's export scope (`tag`, an address book's tag, or everything)."""
    tag = cfg.tag
    if cfg.address_book:
        book = next((b for b in store.list_address_books() if b.book_id == cfg.address_book), None)
        if book is None or not book.tag:
            raise ValueError(f"Address book {cfg.address_book!r} doesn't exist or has no tag")
        tag = book.tag
    return Scope(all_contacts=cfg.all_contacts, tag=tag)


def limits_for(cfg: Any) -> Limits:
    return Limits(max_writes=cfg.max_writes, max_change_percent=cfg.max_change_percent)
