from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC as UTC_TZ
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Table,
    and_,
    case,
    create_engine,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.engine import RowMapping

from app.core import activity_store as activity
from app.core import history_store as history
from app.core import webhook_outbox as outbox
from app.core.identifiers import digits_only, fold, identifiers_from_canonical, search_text
from app.core.names import name_key
from app.db.tables import (
    CONTACT_CHILD_TABLES,
    accounts_table,
    address_books_table,
    auth_events_table,
    conflicts_table,
    contact_versions_table,
    contacts_table,
    credentials_table,
    identifiers_table,
    media_table,
    merge_events_table,
    metadata,
    oauth_flows_table,
    operator_settings_table,
    raw_fields_table,
    review_queue_table,
    sessions_table,
    shared_identifiers_table,
    source_record_revisions_table,
    source_records_table,
    sync_job_runs_table,
    sync_jobs_table,
    sync_run_items_table,
    sync_runs_table,
    sync_state_table,
    tenants_table,
    tombstones_table,
)
from app.schemas.auth import AuthEvent, Credential, Session
from app.schemas.contact import (
    AccountConfig,
    AddressBook,
    Conflict,
    Contact,
    MergeEvent,
    Photo,
    RawField,
    ReviewQueueItem,
    SharedIdentifier,
    SharedIdentifierSuggestion,
    SourceRecord,
    SyncJob,
    SyncJobRun,
    SyncRun,
    SyncRunItem,
    TenantConfig,
    Tombstone,
)

SELF_CONTACT = "self_contact_id"

# Stay well under SQLite's bound-parameter limit when loading children with IN (...).
_IN_CHUNK = 500


class StaleWrite(Exception):
    """A conditional write found the contact changed since the version the caller read."""
# What a contact is read from: the canonical JSON plus the columns kept outside it.
_CONTACT_COLUMNS = (contacts_table.c.canonical_json, contacts_table.c.sync_seq, contacts_table.c.last_interaction_at, contacts_table.c.keep_in_touch_days, contacts_table.c.archived_at)
_LIKE_ESCAPE = re.compile(r"([\\%_])")


def _like(term: str) -> str:
    return f"%{_LIKE_ESCAPE.sub(r'\\\1', term)}%"


def _folded_name() -> ColumnElement[str]:
    """The contact's display name, folded: it is the first line of search_text."""
    return func.substr(contacts_table.c.search_text, 1, func.length(func.coalesce(contacts_table.c.display_name, "")))


def _deceased(payload: Any) -> bool:
    """Whether a stored canonical payload is of someone who has died."""
    if isinstance(payload, str):
        payload = json.loads(payload)
    return bool(payload.get("deceased")) or any(e.get("kind") == "deceased" for e in payload.get("events") or [])


class ContactStore:
    """Persistence for canonical contacts and operational state.

    The schema is owned by Alembic (`app.db.migrate.ensure_schema`). This class never creates or
    alters tables.
    """

    def __init__(self, database_url: str, default_region: str = "US") -> None:
        self.database_url = database_url
        self.default_region = default_region
        self.engine: Engine = create_engine(database_url, future=True)

    @contextmanager
    def _connect(self) -> Iterator[Connection]:
        with self.engine.begin() as connection:
            yield connection

    def dispose(self) -> None:
        self.engine.dispose()

    def reset(self, *, force: bool = False) -> None:
        """Delete every row in every table, keeping the schema and migration state.

        Allowed only when WEAVER_ENV=test, or when the caller passes force=True explicitly
        (e.g. the dev seed script), so a stray test run can never wipe a real database.
        """
        if not force and os.getenv("WEAVER_ENV") != "test":
            raise RuntimeError(f"Refusing to reset {self.database_url}: set WEAVER_ENV=test or pass force=True")
        with self._connect() as connection:
            for table in reversed(metadata.sorted_tables):
                connection.execute(delete(table))

    # ------------------------------------------------------------------ upsert helper

    def _upsert(self, connection: Connection, table: Table, values: dict[str, Any], key: Sequence[str]) -> None:
        if self.engine.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert
        stmt = dialect_insert(table).values(**values)
        updates = {name: stmt.excluded[name] for name in values if name not in key}
        stmt = stmt.on_conflict_do_update(index_elements=list(key), set_=updates) if updates else stmt.on_conflict_do_nothing(index_elements=list(key))
        connection.execute(stmt)

    # ------------------------------------------------------------------ contacts

    def upsert(self, contact: Contact, *, delete_contact_ids: Iterable[str] = (), expected_seq: int | None = None) -> Contact:
        """Insert or replace a contact and all its child rows in one transaction.

        `delete_contact_ids` are removed in the same transaction, before the write. Merge uses this so the
        winner can take over the losers' conflicts and source records without violating the
        unique conflict_id constraint, and without a window where both copies exist.

        `expected_seq` makes the write conditional (an edit with If-Match): it raises `StaleWrite`
        unless the stored contact is still at that `sync_seq`. The check is an UPDATE, so it takes
        the row's write lock and a concurrent writer can't slip in between check and write. The
        change counter is locked first, as every contact write does, so the lock order is the same.
        """
        contact = Contact.model_validate(contact.model_dump(mode="python"))
        with self._connect() as connection:
            if expected_seq is not None:
                connection.execute(update(sync_state_table).where(sync_state_table.c.name == "contacts").values(value=sync_state_table.c.value))
                t = contacts_table
                claimed = connection.execute(update(t).where(t.c.contact_id == contact.contact_id, t.c.sync_seq == expected_seq).values(sync_seq=t.c.sync_seq)).rowcount
                if claimed != 1:
                    raise StaleWrite(contact.contact_id)
            for doomed in delete_contact_ids:
                if doomed != contact.contact_id:
                    self._delete_contact(connection, doomed)
            t = contacts_table
            before = connection.execute(select(t.c.canonical_json, t.c.retention_state).where(t.c.contact_id == contact.contact_id)).first()
            old = (before.canonical_json, history.stored_photos(connection, contact.contact_id)) if before is not None else None
            payload = self._write_contact(connection, contact)
            history.record_version(connection, contact.contact_id, old, payload, self._photo_payloads(contact))
            self._emit_contact(connection, contact, before, payload)
        return contact

    @staticmethod
    def _photo_payloads(contact: Contact) -> list[dict]:
        return [p.model_dump(mode="json") for p in contact.photos]

    def _stored_state(self, connection: Connection, contact_id: str) -> tuple[dict, list[dict]] | None:
        """A contact's payload and photos as they are now, before a write replaces them."""
        payload = connection.execute(select(contacts_table.c.canonical_json).where(contacts_table.c.contact_id == contact_id)).scalar_one_or_none()
        return (payload, history.stored_photos(connection, contact_id)) if payload is not None else None

    @staticmethod
    def _emit_contact(connection: Connection, contact: Contact, before: Any, payload: dict) -> None:
        """Webhook event for a contact write: created, deleted (hidden), or updated, and
        nothing when the write changed nothing a receiver could see."""
        if before is None:
            event = "contact.created" if contact.retention_state == "active" else None
        elif before.retention_state == "active" and contact.retention_state != "active":
            event = "contact.deleted"
        else:
            ignored = ("updated_at", "sync_seq")
            old = {k: v for k, v in (before.canonical_json or {}).items() if k not in ignored}
            new = {k: v for k, v in payload.items() if k not in ignored}
            event = "contact.updated" if old != new else None
        if event:
            outbox.emit(connection, event, outbox.contact_data(contact))

    def _write_contact(self, connection: Connection, contact: Contact) -> dict:
        payload = contact.model_dump(mode="json")
        payload.pop("last_interaction_at", None)  # a column, kept up to date by interaction writes
        payload.pop("keep_in_touch_days", None)  # a column, set on its own (set_keep_in_touch)
        payload.pop("archived_at", None)  # a column, set on its own (set_archived)
        identifiers = identifiers_from_canonical(payload, self.default_region)
        for child in ("source_records", "raw_fields", "photos", "conflicts", "tombstones"):
            payload[child] = []
        values = {
            "contact_id": contact.contact_id,
            "display_name": contact.display_name,
            "primary_email": contact.emails[0].value if contact.emails else None,
            "primary_phone": contact.phones[0].value if contact.phones else None,
            "canonical_json": payload,
            "created_at": contact.created_at,
            "updated_at": contact.updated_at,
            "retention_state": contact.retention_state,
            "merged_into": contact.merged_into,
            "sync_seq": self._next_seq(connection),
            "search_text": search_text(payload),
        }
        contact.sync_seq = values["sync_seq"]
        self._upsert(connection, contacts_table, values, ["contact_id"])
        self._replace_children(connection, contact, identifiers)
        return payload

    def _next_seq(self, connection: Connection, name: str = "contacts") -> int:
        """Bump a change counter inside the caller's transaction. The UPDATE takes a row lock that is
        held until commit, so writers get counter values in commit order (no change can be skipped
        by a client that synced in between)."""
        t = sync_state_table
        value = connection.execute(update(t).where(t.c.name == name).values(value=t.c.value + 1).returning(t.c.value)).scalar_one_or_none()
        if value is None:
            connection.execute(insert(t).values(name=name, value=1))
            return 1
        return value

    def current_seq(self, name: str = "contacts") -> int:
        with self.engine.connect() as connection:
            return connection.execute(select(sync_state_table.c.value).where(sync_state_table.c.name == name)).scalar_one_or_none() or 0

    def list_changed_since(self, seq: int) -> list[Contact]:
        """Every contact written after `seq`, hidden ones included (they are deletions for clients)."""
        stmt = select(*_CONTACT_COLUMNS).where(contacts_table.c.sync_seq > seq).order_by(contacts_table.c.sync_seq.asc())
        with self.engine.connect() as connection:
            return self._hydrate(connection, connection.execute(stmt).mappings().all())

    def get(self, contact_id: str) -> Contact | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(*_CONTACT_COLUMNS).where(contacts_table.c.contact_id == contact_id)).mappings().first()
            if not row:
                return None
            return self._hydrate(connection, [row])[0]

    def get_many(self, contact_ids: Iterable[str], *, children: bool = True) -> dict[str, Contact]:
        """Several contacts in a few queries. `children=False` skips source records, raw lines, photos,
        conflicts and tombstones, for callers that only read names and merge state."""
        ids = list(dict.fromkeys(contact_ids))
        rows: list[RowMapping] = []
        with self.engine.connect() as connection:
            for start in range(0, len(ids), _IN_CHUNK):
                stmt = select(*_CONTACT_COLUMNS).where(contacts_table.c.contact_id.in_(ids[start : start + _IN_CHUNK]))
                rows += connection.execute(stmt).mappings().all()
            contacts = self._hydrate(connection, rows) if children else self._hydrate_bare(rows)
        return {c.contact_id: c for c in contacts}

    def list(self, query: str | None = None, *, limit: int | None = None, offset: int = 0, include_hidden: bool = False, retention_state: str | None = None, sort: str = "name", archived: str = "include") -> list[Contact]:
        """Active contacts (merged and deleted ones are hidden unless `include_hidden`). A
        `retention_state` lists only contacts in that state (the console's Trash: `deleted`).
        `sort="last_interaction"`: most recently in touch first, never-contacted last. By name, a
        search lists contacts whose own name matches before those that match on something else."""
        t = contacts_table
        by_name = (t.c.display_name.asc().nullslast(), t.c.contact_id.asc())
        order: tuple[ColumnElement[Any], ...] = by_name
        if sort == "last_interaction":
            order = (t.c.last_interaction_at.desc().nullslast(), *by_name)
        elif query and query.strip():
            in_name = and_(*(_folded_name().like(_like(term), escape="\\") for term in fold(query).split()))
            order = (case((in_name, 0), else_=1), *by_name)
        stmt = select(*_CONTACT_COLUMNS).order_by(*order)
        stmt = self._archived(self._retention(self._apply_search(stmt, query), include_hidden, retention_state), archived)
        if limit is not None:
            stmt = stmt.limit(limit).offset(offset)
        elif offset:
            stmt = stmt.offset(offset)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
            return self._hydrate(connection, rows)

    def count(self, query: str | None = None, *, include_hidden: bool = False, retention_state: str | None = None, archived: str = "include") -> int:
        stmt = self._archived(self._retention(self._apply_search(select(func.count()).select_from(contacts_table), query), include_hidden, retention_state), archived)
        with self.engine.connect() as connection:
            return connection.execute(stmt).scalar_one()

    @staticmethod
    def _archived(stmt, archived: str):
        """`include` (default), `exclude` (the console's list) or `only` archived contacts."""
        if archived == "exclude":
            return stmt.where(contacts_table.c.archived_at.is_(None))
        if archived == "only":
            return stmt.where(contacts_table.c.archived_at.is_not(None))
        return stmt

    def set_archived(self, contact_id: str, when: datetime | None) -> bool:
        """Archive (or, with None, unarchive) a contact. A column: no sync_seq bump, nothing syncs."""
        with self._connect() as connection:
            return connection.execute(update(contacts_table).where(contacts_table.c.contact_id == contact_id).values(archived_at=when)).rowcount == 1

    def get_setting(self, name: str) -> Any:
        with self.engine.connect() as connection:
            return connection.execute(select(operator_settings_table.c.value_json).where(operator_settings_table.c.name == name)).scalar_one_or_none()

    def set_setting(self, name: str, value: Any) -> None:
        with self._connect() as connection:
            self._upsert(connection, operator_settings_table, {"name": name, "value_json": value, "updated_at": datetime.now(UTC_TZ)}, ["name"])

    @staticmethod
    def _retention(stmt, include_hidden: bool, retention_state: str | None):
        if retention_state is not None:
            return stmt.where(contacts_table.c.retention_state == retention_state)
        return stmt if include_hidden else stmt.where(contacts_table.c.retention_state == "active")

    def _apply_search(self, stmt, query: str | None):
        """Every word of the query must match somewhere: any searchable text (search_text), a
        normalized email, or, for 3+ digits, a phone number however it was formatted. A related
        person who is you doesn't count: most contacts can name you, so your name would find them all."""
        if not query or not query.strip():
            return stmt
        searchable = self._without_self(contacts_table.c.search_text)
        for term in fold(query).split():
            # Uncorrelated IN-subqueries: the identifier scan runs once, not once per contact row (a
            # correlated EXISTS made SQLite rescan the phone index per contact: 1.7 s at 5k contacts).
            matching_ids = select(identifiers_table.c.contact_id).where(identifiers_table.c.value.like(_like(term), escape="\\"))
            conditions = [searchable.like(_like(term), escape="\\"), _folded_name().like(_like(term), escape="\\"), contacts_table.c.activity_text.like(_like(term), escape="\\"), contacts_table.c.contact_id.in_(matching_ids)]
            digits = digits_only(term)
            if len(digits) >= 3:
                phone_ids = select(identifiers_table.c.contact_id).where(identifiers_table.c.kind == "phone", identifiers_table.c.value.like(f"%{digits}%"))
                conditions.append(contacts_table.c.contact_id.in_(phone_ids))
            stmt = stmt.where(or_(*conditions))
        return stmt

    def _without_self(self, search_text: ColumnElement[str]) -> ColumnElement[str]:
        """`search_text` without the lines that are exactly your own name (see `_apply_search`)."""
        with self.engine.connect() as connection:
            me = self.self_contact_id(connection)
            name = connection.execute(select(contacts_table.c.display_name).where(contacts_table.c.contact_id == me)).scalar_one_or_none() if me else None
        if not name or not name.strip():
            return search_text
        # Doubled newlines give each line its own pair, so repeated lines are all removed.
        lines = func.replace(literal("\n") + search_text + literal("\n"), "\n", "\n\n")
        return func.replace(lines, f"\n{fold(name.strip())}\n", "\n")

    def set_keep_in_touch(self, contact_id: str, days: int | None) -> bool:
        """Weaver-only state: no sync_seq bump, so devices have nothing to fetch."""
        with self._connect() as connection:
            return connection.execute(update(contacts_table).where(contacts_table.c.contact_id == contact_id).values(keep_in_touch_days=days)).rowcount == 1

    def custom_field_keys(self, limit: int = 200) -> list[str]:
        """The custom-field keys in use on active contacts, most used first.
        Keys are compared without case and shown in their most common spelling."""
        counts: Counter[str] = Counter()
        spellings: dict[str, Counter[str]] = defaultdict(Counter)
        with self.engine.connect() as connection:
            rows = connection.execute(select(contacts_table.c.canonical_json).where(contacts_table.c.retention_state == "active"))
            for (payload,) in rows:
                if isinstance(payload, str):
                    payload = json.loads(payload)
                for item in payload.get("custom_fields") or []:
                    key = (item.get("key") or "").strip()
                    if key:
                        counts[key.casefold()] += 1
                        spellings[key.casefold()][key] += 1
        ranked = sorted(counts, key=lambda k: (-counts[k], k))[:limit]
        # The most used spelling; a tie goes to the first in code-point order (capitals first), so
        # the answer doesn't depend on the order the database returns rows in.
        return [min(spellings[k].items(), key=lambda item: (-item[1], item[0]))[0] for k in ranked]

    def keep_in_touch_rows(self) -> list[RowMapping]:
        """Active, living contacts with a keep-in-touch cadence: id, name, cadence and last interaction."""
        t = contacts_table
        stmt = select(t.c.contact_id, t.c.display_name, t.c.keep_in_touch_days, t.c.last_interaction_at, t.c.canonical_json).where(t.c.keep_in_touch_days.is_not(None), t.c.retention_state == "active", t.c.archived_at.is_(None))
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [row for row in rows if not _deceased(row["canonical_json"])]

    def mark_tombstone(self, contact_id: str, tombstone: Tombstone) -> Contact | None:
        contact = self.get(contact_id)
        if not contact:
            return None
        contact.tombstones = [existing for existing in contact.tombstones if not (existing.source == tombstone.source and existing.source_record_id == tombstone.source_record_id)] + [tombstone]
        contact.updated_at = max(contact.updated_at, tombstone.source_deleted_at)
        return self.upsert(contact)

    def delete_contact(self, contact_id: str) -> None:
        with self._connect() as connection:
            self._delete_contact(connection, contact_id)

    def _delete_contact(self, connection: Connection, contact_id: str) -> None:
        t = contacts_table
        row = connection.execute(select(t.c.display_name, t.c.retention_state).where(t.c.contact_id == contact_id)).first()
        if row is not None and row.retention_state == "active":
            outbox.emit(connection, "contact.deleted", {"contact_id": contact_id, "display_name": row.display_name, "retention_state": "purged"})
        for table in (*CONTACT_CHILD_TABLES, contacts_table):
            connection.execute(delete(table).where(table.c.contact_id == contact_id))
        activity.forget_contact(connection, contact_id)
        # A removed row can't be reported as a CardDAV deletion, so sync tokens from before it stop
        # being valid: those clients do a full resync instead.
        floor = self._next_seq(connection)
        t = sync_state_table
        if connection.execute(update(t).where(t.c.name == "contacts_floor").values(value=floor)).rowcount == 0:
            connection.execute(insert(t).values(name="contacts_floor", value=floor))

    def _replace_children(self, connection: Connection, contact: Contact, identifiers: list[tuple[str, str]]) -> None:
        for table in CONTACT_CHILD_TABLES:
            connection.execute(delete(table).where(table.c.contact_id == contact.contact_id))
        cid = contact.contact_id
        if contact.source_records:
            connection.execute(insert(source_records_table), [{"contact_id": cid, "source": r.source, "source_record_id": r.source_record_id, "raw_payload": r.raw_payload, "imported_at": r.imported_at, "etag": r.etag, "change_key": r.change_key, "sync_cursor": r.sync_cursor, "metadata_json": r.metadata} for r in contact.source_records])
        if contact.raw_fields:
            connection.execute(insert(raw_fields_table), [{"contact_id": cid, "group_name": f.group, "field_name": f.name, "params_json": f.params, "field_value": f.value, "line": f.line, "source": f.source, "source_record_id": f.source_record_id} for f in contact.raw_fields])
        if contact.photos:
            connection.execute(insert(media_table), [{"contact_id": cid, "media_kind": "photo", "payload_json": p.model_dump(mode="json")} for p in contact.photos])
        if contact.conflicts:
            connection.execute(insert(conflicts_table), [{"contact_id": cid, "conflict_id": c.conflict_id, "field_name": c.field, "values_json": c.values, "reason": c.reason, "winner_source": c.winner_source, "value_sources_json": [p.model_dump(mode="json") if p else None for p in c.value_sources] or None, "status": c.status, "resolution_note": c.resolution_note, "resolved_at": c.resolved_at, "resolved_by": c.resolved_by} for c in contact.conflicts])
        if contact.tombstones:
            connection.execute(insert(tombstones_table), [{"contact_id": cid, "source": t.source, "source_record_id": t.source_record_id, "source_deleted_at": t.source_deleted_at, "source_deleted_by_sync_run": t.source_deleted_by_sync_run, "weaver_retention_state": t.weaver_retention_state} for t in contact.tombstones])
        if identifiers:
            connection.execute(insert(identifiers_table), [{"contact_id": cid, "kind": kind, "value": value} for kind, value in identifiers])

    @staticmethod
    def _hydrate_bare(rows: Iterable[RowMapping]) -> list[Contact]:
        contacts: list[Contact] = []
        for row in rows:
            payload = row["canonical_json"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            contact = Contact.model_validate(payload)
            contact.sync_seq = row.get("sync_seq") or 0
            contact.last_interaction_at = row.get("last_interaction_at")
            contact.keep_in_touch_days = row.get("keep_in_touch_days")
            contact.archived_at = row.get("archived_at")
            contacts.append(contact)
        return contacts

    def _hydrate(self, connection: Connection, rows: Iterable[RowMapping]) -> list[Contact]:
        """Build contacts from canonical rows, loading child rows in one query per table."""
        contacts = self._hydrate_bare(rows)
        if not contacts:
            return contacts
        ids = [contact.contact_id for contact in contacts]
        children = {table.name: self._children_by_contact(connection, table, ids) for table in (source_records_table, raw_fields_table, media_table, conflicts_table, tombstones_table)}
        for contact in contacts:
            cid = contact.contact_id
            contact.source_records = [SourceRecord(source=r["source"], source_record_id=r["source_record_id"], raw_payload=r["raw_payload"], imported_at=r["imported_at"], etag=r["etag"], change_key=r["change_key"], sync_cursor=r["sync_cursor"], metadata=r["metadata_json"] or {}) for r in children[source_records_table.name][cid]]
            contact.raw_fields = [RawField(group=r["group_name"], name=r["field_name"], params=r["params_json"] or {}, value=r["field_value"], line=r["line"], source=r["source"], source_record_id=r["source_record_id"]) for r in children[raw_fields_table.name][cid]]
            contact.photos = [Photo.model_validate(r["payload_json"]) for r in children[media_table.name][cid] if r["media_kind"] == "photo"]
            contact.conflicts = [self._row_to_conflict(r) for r in children[conflicts_table.name][cid]]
            contact.tombstones = [Tombstone(source=r["source"], source_record_id=r["source_record_id"], source_deleted_at=r["source_deleted_at"], source_deleted_by_sync_run=r["source_deleted_by_sync_run"], weaver_retention_state=r["weaver_retention_state"]) for r in children[tombstones_table.name][cid]]
        return contacts

    def _children_by_contact(self, connection: Connection, table: Table, contact_ids: list[str]) -> dict[str, list[RowMapping]]:
        grouped: dict[str, list[RowMapping]] = defaultdict(list)
        for start in range(0, len(contact_ids), _IN_CHUNK):
            chunk = contact_ids[start : start + _IN_CHUNK]
            for row in connection.execute(select(table).where(table.c.contact_id.in_(chunk)).order_by(table.c.id.asc())).mappings():
                grouped[row["contact_id"]].append(row)
        return grouped

    # ------------------------------------------------------------------ source identity

    def find_contact_id_by_source(self, source: str, source_record_id: str) -> str | None:
        stmt = select(source_records_table.c.contact_id).where(source_records_table.c.source == source, source_records_table.c.source_record_id == source_record_id)
        with self.engine.connect() as connection:
            return connection.execute(stmt).scalar_one_or_none()

    def list_source_keys(self, source: str) -> list[tuple[str, str]]:
        """(contact_id, source_record_id) for every record of a source."""
        stmt = select(source_records_table.c.contact_id, source_records_table.c.source_record_id).where(source_records_table.c.source == source)
        with self.engine.connect() as connection:
            return [(row[0], row[1]) for row in connection.execute(stmt)]

    def list_source_records(self, source: str) -> list[tuple[str, str, dict]]:
        """(contact_id, source_record_id, metadata) for every record of a source, without hydrating contacts."""
        t = source_records_table
        with self.engine.connect() as connection:
            rows = connection.execute(select(t.c.contact_id, t.c.source_record_id, t.c.metadata_json).where(t.c.source == source)).all()
        return [(row[0], row[1], row[2] or {}) for row in rows]

    def latest_revision_hash(self, source: str, source_record_id: str) -> str | None:
        stmt = (
            select(source_record_revisions_table.c.content_hash)
            .where(source_record_revisions_table.c.source == source, source_record_revisions_table.c.source_record_id == source_record_id)
            .order_by(source_record_revisions_table.c.last_seen_at.desc(), source_record_revisions_table.c.id.desc())
            .limit(1)
        )
        with self.engine.connect() as connection:
            return connection.execute(stmt).scalar_one_or_none()

    def record_revision(self, source: str, source_record_id: str, content_hash: str, raw_payload: str, seen_at: datetime) -> None:
        values = {"source": source, "source_record_id": source_record_id, "content_hash": content_hash, "raw_payload": raw_payload, "first_seen_at": seen_at, "last_seen_at": seen_at}
        if self.engine.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert
        stmt = dialect_insert(source_record_revisions_table).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["source", "source_record_id", "content_hash"], set_={"last_seen_at": stmt.excluded.last_seen_at})
        with self._connect() as connection:
            connection.execute(stmt)

    def list_revisions(self, source: str, source_record_id: str) -> list[dict[str, Any]]:
        stmt = select(source_record_revisions_table).where(source_record_revisions_table.c.source == source, source_record_revisions_table.c.source_record_id == source_record_id).order_by(source_record_revisions_table.c.first_seen_at.asc(), source_record_revisions_table.c.id.asc())
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(stmt).mappings()]

    def sources_of(self, contact_ids: Iterable[str]) -> dict[str, set[str]]:
        """contact_id -> the sources of its records."""
        ids = list(dict.fromkeys(contact_ids))
        found: dict[str, set[str]] = defaultdict(set)
        with self.engine.connect() as connection:
            for start in range(0, len(ids), _IN_CHUNK):
                stmt = select(source_records_table.c.contact_id, source_records_table.c.source).where(source_records_table.c.contact_id.in_(ids[start : start + _IN_CHUNK]))
                for contact_id, source in connection.execute(stmt):
                    found[contact_id].add(source)
        return found

    def list_bare(self) -> list[Contact]:
        """Every active contact without child rows (names, organization, merge state)."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(*_CONTACT_COLUMNS).where(contacts_table.c.retention_state == "active")).mappings().all()
        return self._hydrate_bare(rows)

    def find_same_name(self, contact: Contact, *, first_name_alone: bool = False) -> list[Contact]:
        """Other active contacts with the same first and last name (app.core.names), without child rows.
        `first_name_alone` also matches a one-word name with the same one-word name."""
        from app.core.names import full_name_key, name_key

        key_of = name_key if first_name_alone else full_name_key
        key = key_of(contact)
        if key is None:
            return []
        # A cheap filter on the folded search text, then the exact comparison in Python.
        stmt = select(*_CONTACT_COLUMNS).where(
            contacts_table.c.retention_state == "active", contacts_table.c.contact_id != contact.contact_id, contacts_table.c.search_text.like(f"%{key[0]}%")
        )
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [c for c in self._hydrate_bare(rows) if key_of(c) == key]

    def find_contacts_sharing_identifiers(self, identifiers: Sequence[tuple[str, str]], *, exclude_contact_id: str | None = None) -> dict[str, list[tuple[str, str]]]:
        """contact_id -> the (kind, value) pairs it shares with `identifiers`. Values marked shared
        (an office line many contacts have) never count."""
        shared = self.shared_identifier_keys()
        identifiers = [pair for pair in identifiers if pair not in shared]
        if not identifiers:
            return {}
        matches: dict[str, list[tuple[str, str]]] = defaultdict(list)
        with self.engine.connect() as connection:
            for kind in {kind for kind, _ in identifiers}:
                values = [value for k, value in identifiers if k == kind]
                active = select(contacts_table.c.contact_id).where(contacts_table.c.retention_state == "active")
                stmt = select(identifiers_table.c.contact_id, identifiers_table.c.value).where(identifiers_table.c.kind == kind, identifiers_table.c.value.in_(values), identifiers_table.c.contact_id.in_(active))
                if exclude_contact_id:
                    stmt = stmt.where(identifiers_table.c.contact_id != exclude_contact_id)
                for contact_id, value in connection.execute(stmt):
                    matches[contact_id].append((kind, value))
        return dict(matches)

    # ------------------------------------------------------------------ photos

    def list_photos(self) -> list[tuple[str, Photo]]:
        """(contact_id, photo) for every stored photo of an active contact."""
        active = select(contacts_table.c.contact_id).where(contacts_table.c.retention_state == "active")
        with self.engine.connect() as connection:
            rows = connection.execute(select(media_table.c.contact_id, media_table.c.payload_json).where(media_table.c.media_kind == "photo", media_table.c.contact_id.in_(active))).all()
        return [(cid, Photo.model_validate(payload)) for cid, payload in rows]

    def contact_ids_with_photos(self) -> set[str]:
        """Contacts with a stored photo, without reading any of them."""
        with self.engine.connect() as connection:
            return set(connection.execute(select(media_table.c.contact_id).where(media_table.c.media_kind == "photo").distinct()).scalars())

    def contact_ids_with_photo_refs(self) -> list[str]:
        """Active contacts with an iCloud photo stored as a reference only (no bytes yet)."""
        from app.services.sync.icloud_photos import unfetched

        return list(dict.fromkeys(cid for cid, photo in self.list_photos() if unfetched(photo)))

    # ------------------------------------------------------------------ shared identifiers

    def list_shared_identifiers(self) -> list[SharedIdentifier]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(shared_identifiers_table).order_by(shared_identifiers_table.c.kind, shared_identifiers_table.c.value)).mappings().all()
        return [SharedIdentifier(**dict(row)) for row in rows]

    def shared_identifier_keys(self) -> set[tuple[str, str]]:
        """Identifiers that never link contacts: the ones marked shared, plus the self contact's
        email addresses, so your own address on other cards (a family member's, an
        assistant's) never suggests a duplicate of you or matches you to a meeting."""
        with self.engine.connect() as connection:
            keys = {(kind, value) for kind, value in connection.execute(select(shared_identifiers_table.c.kind, shared_identifiers_table.c.value))}
            me = self.self_contact_id(connection)
            if me:
                keys |= {(kind, value) for kind, value in connection.execute(select(identifiers_table.c.kind, identifiers_table.c.value).where(identifiers_table.c.contact_id == me, identifiers_table.c.kind == "email"))}
        return keys

    def self_contact_id(self, connection: Connection | None = None) -> str | None:
        """The contact that is the operator, following merges; None when unset or gone."""
        def read(conn: Connection) -> str | None:
            t = contacts_table
            current = conn.execute(select(operator_settings_table.c.value_json).where(operator_settings_table.c.name == SELF_CONTACT)).scalar_one_or_none()
            for _ in range(10):
                if not current:
                    return None
                row = conn.execute(select(t.c.retention_state, t.c.merged_into).where(t.c.contact_id == current)).first()
                if row is None:
                    return None
                if row.retention_state == "merged" and row.merged_into:
                    current = row.merged_into
                    continue
                return current if row.retention_state == "active" else None
            return None

        if connection is not None:
            return read(connection)
        with self.engine.connect() as conn:
            return read(conn)

    def upsert_shared_identifier(self, item: SharedIdentifier) -> SharedIdentifier:
        with self._connect() as connection:
            self._upsert(connection, shared_identifiers_table, item.model_dump(), ["kind", "value"])
        return item

    def delete_shared_identifier(self, kind: str, value: str) -> bool:
        with self._connect() as connection:
            return connection.execute(delete(shared_identifiers_table).where(shared_identifiers_table.c.kind == kind, shared_identifiers_table.c.value == value)).rowcount == 1

    def common_identifiers(self, min_people: int = 3, limit: int = 20) -> list[SharedIdentifierSuggestion]:
        """Values that `min_people` or more differently named active contacts have and that aren't marked shared yet,
        most common first. Three cards for one person don't count: what they have in common is a duplicate."""
        active = select(contacts_table.c.contact_id).where(contacts_table.c.retention_state == "active")
        common = (
            select(identifiers_table.c.kind, identifiers_table.c.value)
            .where(identifiers_table.c.contact_id.in_(active))
            .group_by(identifiers_table.c.kind, identifiers_table.c.value)
            .having(func.count(func.distinct(identifiers_table.c.contact_id)) >= min_people)
            .subquery()
        )
        stmt = (
            select(identifiers_table.c.kind, identifiers_table.c.value, identifiers_table.c.contact_id)
            .join(common, and_(identifiers_table.c.kind == common.c.kind, identifiers_table.c.value == common.c.value))
            .where(identifiers_table.c.contact_id.in_(active))
            .distinct()
        )
        shared = self.shared_identifier_keys()
        holders: dict[tuple[str, str], list[str]] = {}
        with self.engine.connect() as connection:
            for kind, value, contact_id in connection.execute(stmt):
                if (kind, value) not in shared:
                    holders.setdefault((kind, value), []).append(contact_id)
        contacts = self.get_many({cid for ids in holders.values() for cid in ids}, children=False)
        suggestions = []
        for (kind, value), ids in holders.items():
            found = [contacts[cid] for cid in ids if cid in contacts]
            if len({name_key(c) or c.contact_id for c in found}) < min_people:
                continue
            names = sorted({c.display_name or "(no name)" for c in found})
            suggestions.append(SharedIdentifierSuggestion(kind=kind, value=value, contact_count=len(found), names=names[:5]))
        return sorted(suggestions, key=lambda s: (-s.contact_count, s.value))[:limit]

    # ------------------------------------------------------------------ conflicts

    def list_conflicts(self, status: str | None = None) -> list[tuple[str, str | None, Conflict]]:
        """(contact_id, display_name, conflict) for every conflict, optionally filtered by status."""
        stmt = select(conflicts_table, contacts_table.c.display_name).join(contacts_table, contacts_table.c.contact_id == conflicts_table.c.contact_id).order_by(conflicts_table.c.id.asc())
        if status:
            stmt = stmt.where(conflicts_table.c.status == status)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [(row["contact_id"], row["display_name"], self._row_to_conflict(row)) for row in rows]

    def find_contact_id_for_conflict(self, conflict_id: str) -> str | None:
        with self.engine.connect() as connection:
            return connection.execute(select(conflicts_table.c.contact_id).where(conflicts_table.c.conflict_id == conflict_id)).scalar_one_or_none()

    def list_open_conflicts_without_review(self) -> list[tuple[str, Conflict]]:
        reviewed = select(review_queue_table.c.related_conflict_id).where(review_queue_table.c.related_conflict_id.is_not(None))
        stmt = select(conflicts_table).where(conflicts_table.c.status == "open", conflicts_table.c.conflict_id.not_in(reviewed)).order_by(conflicts_table.c.id.asc())
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [(row["contact_id"], self._row_to_conflict(row)) for row in rows]

    # ------------------------------------------------------------------ sync runs

    def upsert_sync_run(self, sync_run: SyncRun, items: list[SyncRunItem] | None = None) -> SyncRun:
        values = {"sync_run_id": sync_run.sync_run_id, "source_system": sync_run.source_system, "direction": sync_run.direction, "started_at": sync_run.started_at, "completed_at": sync_run.completed_at, "status": sync_run.status, "cursor": sync_run.cursor, "delta_token": sync_run.delta_token, "records_seen": sync_run.records_seen, "records_created": sync_run.records_created, "records_updated": sync_run.records_updated, "records_conflicted": sync_run.records_conflicted, "records_tombstoned": sync_run.records_tombstoned, "error_summary": sync_run.error_summary, "config_json": sync_run.config}
        with self._connect() as connection:
            self._upsert(connection, sync_runs_table, values, ["sync_run_id"])
            if items is not None:
                connection.execute(delete(sync_run_items_table).where(sync_run_items_table.c.sync_run_id == sync_run.sync_run_id))
                if items:
                    connection.execute(insert(sync_run_items_table), [{"item_id": item.item_id, "sync_run_id": item.sync_run_id, "source_record_id": item.source_record_id, "contact_id": item.contact_id, "status": item.status, "action": item.action, "detail_json": item.detail, "created_at": item.created_at} for item in items])
        return sync_run

    def list_sync_runs(self, *, limit: int | None = None) -> list[SyncRun]:
        stmt = select(sync_runs_table).order_by(sync_runs_table.c.started_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [self._row_to_sync_run(row) for row in rows]

    def list_changing_runs(self, *, limit: int, before: datetime | None = None) -> list[SyncRun]:
        """Runs that changed something, or were stopped, newest first (most runs find nothing to do)."""
        t = sync_runs_table
        stmt = select(t).where(or_(t.c.records_created > 0, t.c.records_updated > 0, t.c.records_tombstoned > 0, t.c.status == "failed"), t.c.source_system.not_in(("microsoft_calendar", "ics_calendar")))
        if before is not None:
            stmt = stmt.where(t.c.started_at < before)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt.order_by(t.c.started_at.desc()).limit(limit)).mappings().all()
        return [self._row_to_sync_run(row) for row in rows]

    def update_run_item(self, item: SyncRunItem) -> None:
        t = sync_run_items_table
        with self._connect() as connection:
            connection.execute(update(t).where(t.c.item_id == item.item_id).values(detail_json=item.detail))

    def versions_around_run(self, sync_run_id: str) -> dict[str, list[RowMapping]]:
        """For each contact a run changed, all its versions, oldest first."""
        t = contact_versions_table
        touched = select(t.c.contact_id).where(t.c.sync_run_id == sync_run_id)
        grouped: dict[str, list[RowMapping]] = defaultdict(list)
        with self.engine.connect() as connection:
            for row in connection.execute(select(t).where(t.c.contact_id.in_(touched)).order_by(t.c.version_id)).mappings():
                grouped[row["contact_id"]].append(row)
        return grouped

    def count_sync_runs(self) -> int:
        return self._count(sync_runs_table)

    def get_sync_run(self, sync_run_id: str) -> tuple[SyncRun | None, list[SyncRunItem]]:
        with self.engine.connect() as connection:
            row = connection.execute(select(sync_runs_table).where(sync_runs_table.c.sync_run_id == sync_run_id)).mappings().first()
            item_rows = connection.execute(select(sync_run_items_table).where(sync_run_items_table.c.sync_run_id == sync_run_id).order_by(sync_run_items_table.c.id.asc())).mappings().all()
        return (self._row_to_sync_run(row) if row else None, [self._row_to_sync_run_item(item) for item in item_rows])

    # ------------------------------------------------------------------ sync jobs

    def upsert_sync_job(self, job: SyncJob) -> SyncJob:
        job.updated_at = job.updated_at or job.created_at
        values = {"job_id": job.job_id, "name": job.name, "source_system": job.source_system, "direction": job.direction, "enabled": 1 if job.enabled else 0, "schedule_minutes": job.schedule_minutes, "config_json": job.config, "last_run_at": job.last_run_at, "next_run_at": job.next_run_at, "locked_at": job.locked_at, "lease_expires_at": job.lease_expires_at, "locked_by": job.locked_by, "attempts": job.attempts, "max_attempts": job.max_attempts, "last_error": job.last_error, "created_at": job.created_at, "updated_at": job.updated_at, "state_json": job.state}
        with self._connect() as connection:
            self._upsert(connection, sync_jobs_table, values, ["job_id"])
        return job

    def list_sync_jobs(self) -> list[SyncJob]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(sync_jobs_table).order_by(sync_jobs_table.c.created_at.asc())).mappings().all()
        return [self._row_to_sync_job(row) for row in rows]

    def count_sync_jobs(self) -> int:
        return self._count(sync_jobs_table)

    def update_sync_job_settings(self, job: SyncJob, now: datetime) -> bool:
        """Write a job's editable settings, only while no worker holds its lease (False if one does).
        The lease columns aren't written, so a concurrent claim can't be undone."""
        t = sync_jobs_table
        free = or_(t.c.locked_at.is_(None), t.c.lease_expires_at.is_(None), t.c.lease_expires_at < now)
        values = {"name": job.name, "direction": job.direction, "enabled": 1 if job.enabled else 0, "schedule_minutes": job.schedule_minutes, "max_attempts": job.max_attempts, "config_json": job.config, "next_run_at": job.next_run_at, "attempts": job.attempts, "last_error": job.last_error, "updated_at": job.updated_at}
        with self._connect() as connection:
            return connection.execute(update(t).where(t.c.job_id == job.job_id, free).values(**values)).rowcount == 1

    def update_sync_job_state(self, job_id: str, state: dict, *, enabled: bool, next_run_at: datetime | None, now: datetime) -> bool:
        """Write a job's runner state and enabled flag while no worker holds its lease (False if one does)."""
        t = sync_jobs_table
        free = or_(t.c.locked_at.is_(None), t.c.lease_expires_at.is_(None), t.c.lease_expires_at < now)
        with self._connect() as connection:
            return connection.execute(update(t).where(t.c.job_id == job_id, free).values(state_json=state, enabled=1 if enabled else 0, next_run_at=next_run_at, attempts=0, last_error=None, updated_at=now)).rowcount == 1

    def get_sync_job(self, job_id: str) -> SyncJob | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(sync_jobs_table).where(sync_jobs_table.c.job_id == job_id)).mappings().first()
        return self._row_to_sync_job(row) if row else None

    def claim_job(self, job_id: str, worker_id: str, now: datetime, lease: timedelta, *, due_only: bool = False) -> SyncJob | None:
        """Take the job's lease if nobody holds a live one. Atomic: one conditional UPDATE.

        Returns the job (with the new lease) or None when another worker holds it, it isn't due
        (`due_only`), or it doesn't exist. An expired lease is taken over, which is what lets the
        next run proceed after a worker dies mid-job.
        """
        t = sync_jobs_table
        free = or_(t.c.locked_at.is_(None), t.c.lease_expires_at.is_(None), t.c.lease_expires_at < now)
        conditions = [t.c.job_id == job_id, free]
        if due_only:
            conditions += [t.c.enabled == 1, t.c.next_run_at.is_not(None), t.c.next_run_at <= now]
        with self._connect() as connection:
            result = connection.execute(update(t).where(*conditions).values(locked_at=now, lease_expires_at=now + lease, locked_by=worker_id, updated_at=now))
            if result.rowcount != 1:
                return None
            row = connection.execute(select(t).where(t.c.job_id == job_id)).mappings().first()
        return self._row_to_sync_job(row)

    def due_job_ids(self, now: datetime, *, limit: int = 20) -> list[str]:
        """Jobs that are due and not held by a live lease. On Postgres the scan skips rows another
        worker is claiming right now (FOR UPDATE SKIP LOCKED); `claim_job` makes the final call."""
        t = sync_jobs_table
        stmt = (
            select(t.c.job_id)
            .where(t.c.enabled == 1, t.c.next_run_at.is_not(None), t.c.next_run_at <= now, or_(t.c.locked_at.is_(None), t.c.lease_expires_at.is_(None), t.c.lease_expires_at < now))
            .order_by(t.c.next_run_at.asc())
            .limit(limit)
        )
        if self.engine.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        with self._connect() as connection:
            return list(connection.execute(stmt).scalars())

    def release_job(self, job: SyncJob, worker_id: str) -> bool:
        """Write the job's outcome and drop the lease, but only if `worker_id` still holds it."""
        t = sync_jobs_table
        values = {"locked_at": None, "lease_expires_at": None, "locked_by": None, "enabled": 1 if job.enabled else 0, "last_run_at": job.last_run_at, "next_run_at": job.next_run_at, "last_error": job.last_error, "attempts": job.attempts, "updated_at": job.updated_at, "config_json": job.config, "state_json": job.state}
        with self._connect() as connection:
            result = connection.execute(update(t).where(t.c.job_id == job.job_id, t.c.locked_by == worker_id).values(**values))
        return result.rowcount == 1

    def fail_stale_job_runs(self, job_id: str, before: datetime, reason: str) -> int:
        """Runs still marked running from a worker whose lease expired: mark them failed."""
        t = sync_job_runs_table
        with self._connect() as connection:
            result = connection.execute(update(t).where(t.c.job_id == job_id, t.c.status == "running", t.c.started_at < before).values(status="failed", completed_at=before, error_summary=reason))
        return result.rowcount

    def upsert_sync_job_run(self, job_run: SyncJobRun) -> SyncJobRun:
        values = {"job_run_id": job_run.job_run_id, "job_id": job_run.job_id, "sync_run_id": job_run.sync_run_id, "started_at": job_run.started_at, "completed_at": job_run.completed_at, "status": job_run.status, "trigger": job_run.trigger, "records_seen": job_run.records_seen, "records_changed": job_run.records_changed, "error_summary": job_run.error_summary, "metadata_json": job_run.metadata}
        with self._connect() as connection:
            self._upsert(connection, sync_job_runs_table, values, ["job_run_id"])
        return job_run

    def list_sync_job_runs(self, job_id: str | None = None) -> list[SyncJobRun]:
        stmt = select(sync_job_runs_table).order_by(sync_job_runs_table.c.started_at.desc())
        if job_id:
            stmt = stmt.where(sync_job_runs_table.c.job_id == job_id)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [self._row_to_sync_job_run(row) for row in rows]

    # ------------------------------------------------------------------ metrics

    def metrics_snapshot(self, now: datetime) -> dict:
        """Grouped counts for /metrics, in a handful of queries."""
        c, r, j, s = contacts_table, review_queue_table, sync_jobs_table, sync_runs_table
        with self.engine.connect() as connection:
            contacts = dict(connection.execute(select(c.c.retention_state, func.count()).group_by(c.c.retention_state)).all())
            reviews = dict(connection.execute(select(r.c.review_type, func.count()).where(r.c.state == "open").group_by(r.c.review_type)).all())
            jobs = connection.execute(select(j.c.enabled, j.c.next_run_at, j.c.lease_expires_at, j.c.attempts)).all()
            runs = {(src, direction, status): n for src, direction, status, n in connection.execute(select(s.c.source_system, s.c.direction, s.c.status, func.count()).group_by(s.c.source_system, s.c.direction, s.c.status)).all()}
            last = {(src, direction): when for src, direction, when in connection.execute(select(s.c.source_system, s.c.direction, func.max(s.c.completed_at)).where(s.c.status == "completed").group_by(s.c.source_system, s.c.direction)).all() if when is not None}
            counter = connection.execute(select(sync_state_table.c.value).where(sync_state_table.c.name == "contacts")).scalar_one_or_none() or 0
        last = {key: when if isinstance(when, datetime) else datetime.fromisoformat(str(when)) for key, when in last.items()}
        last = {key: when if when.tzinfo else when.replace(tzinfo=UTC_TZ) for key, when in last.items()}
        job_states = {
            "enabled": sum(1 for row in jobs if row.enabled),
            "disabled": sum(1 for row in jobs if not row.enabled),
            "running": sum(1 for row in jobs if row.lease_expires_at is not None and _aware(row.lease_expires_at) > now),
            "due": sum(1 for row in jobs if row.enabled and row.next_run_at is not None and _aware(row.next_run_at) <= now),
            "failing": sum(1 for row in jobs if row.attempts),
        }
        return {"contacts": {state: contacts.get(state, 0) for state in ("active", "merged", "deleted")}, "reviews_open": reviews, "jobs": job_states, "runs": runs, "last_success": last, "change_counter": counter}

    # ------------------------------------------------------------------ OAuth sign-ins in progress

    def save_oauth_flow(self, state: str, provider: str, code_verifier: str, data: dict, created_at: datetime) -> None:
        with self._connect() as connection:
            connection.execute(insert(oauth_flows_table).values(state=state, provider=provider, code_verifier=code_verifier, data_json=data, created_at=created_at))

    def take_oauth_flow(self, state: str, provider: str, not_before: datetime) -> tuple[str, dict] | None:
        """Consume a pending sign-in (single use). Expired flows are swept on the way."""
        t = oauth_flows_table
        with self._connect() as connection:
            row = connection.execute(select(t).where(t.c.state == state, t.c.provider == provider)).mappings().first()
            connection.execute(delete(t).where(or_(t.c.state == state, t.c.created_at < not_before)))
        if row is None or row["created_at"] < not_before:
            return None
        return row["code_verifier"], row["data_json"] or {}

    # ------------------------------------------------------------------ address books

    def list_address_books(self) -> list[AddressBook]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(address_books_table).order_by(address_books_table.c.book_id)).mappings().all()
        return [AddressBook(book_id=r["book_id"], display_name=r["display_name"], tag=r["tag"], description=r["description"], created_at=r["created_at"]) for r in rows]

    def upsert_address_book(self, book: AddressBook) -> AddressBook:
        with self._connect() as connection:
            self._upsert(connection, address_books_table, book.model_dump(), ["book_id"])
        return book

    def delete_address_book(self, book_id: str) -> bool:
        with self._connect() as connection:
            return connection.execute(delete(address_books_table).where(address_books_table.c.book_id == book_id)).rowcount == 1

    # ------------------------------------------------------------------ merges

    def apply_merge(self, winner: Contact, losers: Sequence[Contact], event: MergeEvent) -> Contact:
        """In one transaction: hide the losers (rows kept, children moved to the winner), write the
        winner, and record the merge event."""
        winner = Contact.model_validate(winner.model_dump(mode="python"))
        with self._connect() as connection:
            # Interactions and journal entries are linked rows: record who had which, then hand
            # the losers' to the winner.
            event.links = activity.contact_links(connection, [winner.contact_id, *(loser.contact_id for loser in losers)])
            activity.move_links(connection, [loser.contact_id for loser in losers], winner.contact_id)
            # Keep in touch: the winner's own cadence, else the most frequent of the others.
            cadences = [c.keep_in_touch_days for c in losers if c.keep_in_touch_days]
            if winner.keep_in_touch_days is None and cadences:
                connection.execute(update(contacts_table).where(contacts_table.c.contact_id == winner.contact_id).values(keep_in_touch_days=min(cadences)))
            before = {cid: self._stored_state(connection, cid) for cid in (winner.contact_id, *(loser.contact_id for loser in losers))}
            for loser in losers:
                for table in CONTACT_CHILD_TABLES:
                    connection.execute(delete(table).where(table.c.contact_id == loser.contact_id))
                hidden = loser.model_dump(mode="json") | {"retention_state": "merged", "merged_into": winner.contact_id, "source_records": [], "raw_fields": [], "photos": [], "conflicts": [], "tombstones": []}
                connection.execute(update(contacts_table).where(contacts_table.c.contact_id == loser.contact_id).values(retention_state="merged", merged_into=winner.contact_id, canonical_json=hidden, sync_seq=self._next_seq(connection)))
                history.record_version(connection, loser.contact_id, before[loser.contact_id], hidden, self._photo_payloads(loser), action="merged_into", actor=event.actor, note=winner.display_name)
            payload = self._write_contact(connection, winner)
            history.record_version(connection, winner.contact_id, before[winner.contact_id], payload, self._photo_payloads(winner), action="merged", actor=event.actor, note=", ".join(loser.display_name or "a contact without a name" for loser in losers))
            connection.execute(insert(merge_events_table).values(merge_event_id=event.merge_event_id, winner_id=event.winner_id, loser_ids_json=event.loser_ids, snapshots_json=event.snapshots, merged_at=event.merged_at, actor=event.actor, review_id=event.review_id, links_json=event.links))
            outbox.emit(connection, "contact.merged", outbox.contact_data(winner) | {"merged_ids": [loser.contact_id for loser in losers], "merge_event_id": event.merge_event_id})
        return winner

    def restore_merge(self, event: MergeEvent, actor: str, when: datetime) -> list[Contact]:
        """Undo a merge: put every contact back exactly as its snapshot, in one transaction."""
        restored = [Contact.model_validate(snapshot) for snapshot in event.snapshots]
        with self._connect() as connection:
            before = {contact.contact_id: self._stored_state(connection, contact.contact_id) for contact in restored}
            # Clear the winner's children first so the losers' source keys and conflicts are free again.
            for contact in restored:
                for table in CONTACT_CHILD_TABLES:
                    connection.execute(delete(table).where(table.c.contact_id == contact.contact_id))
            for contact in restored:
                payload = self._write_contact(connection, contact)
                history.record_version(connection, contact.contact_id, before[contact.contact_id], payload, self._photo_payloads(contact), action="unmerged", actor=actor)
            if event.links:
                activity.restore_links(connection, event.links)
            for contact in restored:
                connection.execute(update(contacts_table).where(contacts_table.c.contact_id == contact.contact_id).values(keep_in_touch_days=contact.keep_in_touch_days, archived_at=contact.archived_at))
            connection.execute(update(merge_events_table).where(merge_events_table.c.merge_event_id == event.merge_event_id).values(unmerged_at=when, unmerged_by=actor))
            for contact in restored:  # an unmerge: every contact is back, as it was
                outbox.emit(connection, "contact.updated", outbox.contact_data(contact) | {"unmerged_from": event.merge_event_id})
        return restored

    def list_merge_events(self, contact_id: str | None = None) -> list[MergeEvent]:
        stmt = select(merge_events_table).order_by(merge_events_table.c.merged_at.desc())
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        events = [self._row_to_merge_event(row) for row in rows]
        if contact_id:
            events = [e for e in events if e.winner_id == contact_id or contact_id in e.loser_ids]
        return events

    def _row_to_merge_event(self, row: RowMapping) -> MergeEvent:
        return MergeEvent(merge_event_id=row["merge_event_id"], winner_id=row["winner_id"], loser_ids=row["loser_ids_json"] or [], snapshots=row["snapshots_json"] or [], merged_at=row["merged_at"], actor=row["actor"], review_id=row["review_id"], unmerged_at=row["unmerged_at"], unmerged_by=row["unmerged_by"], links=row["links_json"] or {})

    # ------------------------------------------------------------------ history

    def list_versions(self, contact_id: str) -> list[RowMapping]:
        """Every version of a contact, oldest first (photos as hashes, without their images)."""
        t = contact_versions_table
        with self.engine.connect() as connection:
            return list(connection.execute(select(t).where(t.c.contact_id == contact_id).order_by(t.c.version_id)).mappings())

    def get_version(self, contact_id: str, version_id: int) -> dict[str, Any] | None:
        """One version's snapshot, images included."""
        t = contact_versions_table
        with self.engine.connect() as connection:
            snapshot = connection.execute(select(t.c.snapshot_json).where(t.c.contact_id == contact_id, t.c.version_id == version_id)).scalar_one_or_none()
            return history.with_images(connection, snapshot) if snapshot is not None else None

    def last_deletions(self) -> list[RowMapping]:
        """For each deleted contact, the version that deleted it (none for deletions before history)."""
        v, c = contact_versions_table, contacts_table
        latest = select(func.max(v.c.version_id)).join(c, c.c.contact_id == v.c.contact_id).where(c.c.retention_state == "deleted", v.c.action == "deleted").group_by(v.c.contact_id)
        columns = [column for column in v.c if column.name != "snapshot_json"]
        with self.engine.connect() as connection:
            return list(connection.execute(select(*columns).where(v.c.version_id.in_(latest)).order_by(v.c.version_id.desc())).mappings())

    # ------------------------------------------------------------------ reviews

    def upsert_review(self, review: ReviewQueueItem) -> ReviewQueueItem:
        values = {"review_id": review.review_id, "review_type": review.review_type, "state": review.state, "reason": review.reason, "related_contact_ids_json": review.related_contact_ids, "related_conflict_id": review.related_conflict_id, "related_sync_run_id": review.related_sync_run_id, "chosen_action": review.chosen_action, "actor": review.actor, "resolution_note": review.resolution_note, "payload_json": review.payload, "created_at": review.created_at, "updated_at": review.updated_at, "resolved_at": review.resolved_at}
        with self._connect() as connection:
            existed = connection.execute(select(review_queue_table.c.review_id).where(review_queue_table.c.review_id == review.review_id)).first() is not None
            self._upsert(connection, review_queue_table, values, ["review_id"])
            if not existed and review.state == "open":
                outbox.emit(connection, "review.opened", {"review_id": review.review_id, "review_type": review.review_type, "reason": review.reason, "related_contact_ids": review.related_contact_ids})
        return review

    def list_reviews(self, state: str | None = None, *, related_conflict_id: str | None = None) -> list[ReviewQueueItem]:
        stmt = select(review_queue_table).order_by(review_queue_table.c.created_at.asc())
        if state:
            stmt = stmt.where(review_queue_table.c.state == state)
        if related_conflict_id:
            stmt = stmt.where(review_queue_table.c.related_conflict_id == related_conflict_id)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [self._row_to_review(row) for row in rows]

    def count_reviews(self, state: str | None = None) -> int:
        stmt = select(func.count()).select_from(review_queue_table)
        if state:
            stmt = stmt.where(review_queue_table.c.state == state)
        with self.engine.connect() as connection:
            return connection.execute(stmt).scalar_one()

    def get_review(self, review_id: str) -> ReviewQueueItem | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(review_queue_table).where(review_queue_table.c.review_id == review_id)).mappings().first()
        return self._row_to_review(row) if row else None

    # ------------------------------------------------------------------ tenants & accounts

    def upsert_tenant(self, tenant: TenantConfig) -> TenantConfig:
        values = {"tenant_id": tenant.tenant_id, "name": tenant.name, "integrations_json": tenant.integrations, "created_at": tenant.created_at, "updated_at": tenant.updated_at}
        with self._connect() as connection:
            self._upsert(connection, tenants_table, values, ["tenant_id"])
        return tenant

    def list_tenants(self) -> list[TenantConfig]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(tenants_table).order_by(tenants_table.c.tenant_id.asc())).mappings().all()
        return [TenantConfig(tenant_id=row["tenant_id"], name=row["name"], integrations=row["integrations_json"] or {}, created_at=row["created_at"], updated_at=row["updated_at"]) for row in rows]

    def upsert_account(self, account: AccountConfig) -> AccountConfig:
        values = {"account_id": account.account_id, "tenant_id": account.tenant_id, "provider": account.provider, "username": account.username, "auth_mode": account.auth_mode, "secret_ref": account.secret_ref, "secret_value": account.secret_value, "scopes_json": account.scopes, "metadata_json": account.metadata, "created_at": account.created_at, "updated_at": account.updated_at}
        with self._connect() as connection:
            self._upsert(connection, accounts_table, values, ["account_id"])
        return account

    def list_accounts(self) -> list[AccountConfig]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(accounts_table).order_by(accounts_table.c.username.asc())).mappings().all()
        return [self._row_to_account(row) for row in rows]

    def get_account_by_username(self, username: str) -> AccountConfig | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(accounts_table).where(accounts_table.c.username == username)).mappings().first()
        return self._row_to_account(row) if row else None

    def get_account(self, account_id: str) -> AccountConfig | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(accounts_table).where(accounts_table.c.account_id == account_id)).mappings().first()
        return self._row_to_account(row) if row else None

    # ------------------------------------------------------------------ credentials, sessions, audit

    def upsert_credential(self, credential: Credential) -> Credential:
        values = {"credential_id": credential.credential_id, "account_id": credential.account_id, "kind": credential.kind, "label": credential.label, "secret_hash": credential.secret_hash, "scopes_json": credential.scopes, "created_at": credential.created_at, "last_used_at": credential.last_used_at, "expires_at": credential.expires_at, "revoked_at": credential.revoked_at, "carddav_profile": credential.carddav_profile, "carddav_write": bool(credential.carddav_write), "feed_tag": credential.feed_tag}
        with self._connect() as connection:
            self._upsert(connection, credentials_table, values, ["credential_id"])
        return credential

    def get_credential(self, credential_id: str) -> Credential | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(credentials_table).where(credentials_table.c.credential_id == credential_id)).mappings().first()
        return self._row_to_credential(row) if row else None

    def list_credentials(self, *, account_id: str | None = None, kind: str | None = None) -> list[Credential]:
        stmt = select(credentials_table).order_by(credentials_table.c.created_at.asc())
        if account_id:
            stmt = stmt.where(credentials_table.c.account_id == account_id)
        if kind:
            stmt = stmt.where(credentials_table.c.kind == kind)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [self._row_to_credential(row) for row in rows]

    def touch_credential(self, credential_id: str, when: datetime) -> None:
        with self._connect() as connection:
            connection.execute(update(credentials_table).where(credentials_table.c.credential_id == credential_id).values(last_used_at=when))

    def insert_session(self, session: Session) -> Session:
        with self._connect() as connection:
            connection.execute(insert(sessions_table).values(**session.model_dump()))
        return session

    def get_session(self, session_hash: str) -> Session | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(sessions_table).where(sessions_table.c.session_hash == session_hash)).mappings().first()
        return Session.model_validate(dict(row)) if row else None

    def touch_session(self, session_hash: str, when: datetime) -> None:
        with self._connect() as connection:
            connection.execute(update(sessions_table).where(sessions_table.c.session_hash == session_hash).values(last_seen_at=when))

    def delete_session(self, session_hash: str) -> None:
        with self._connect() as connection:
            connection.execute(delete(sessions_table).where(sessions_table.c.session_hash == session_hash))

    def delete_sessions(self, *, account_id: str | None = None, expired_before: datetime | None = None) -> int:
        stmt = delete(sessions_table)
        if account_id:
            stmt = stmt.where(sessions_table.c.account_id == account_id)
        if expired_before:
            stmt = stmt.where(sessions_table.c.expires_at < expired_before)
        with self._connect() as connection:
            return connection.execute(stmt).rowcount

    def record_auth_event(self, event: AuthEvent) -> None:
        with self._connect() as connection:
            connection.execute(insert(auth_events_table).values(occurred_at=event.occurred_at, kind=event.kind, username=event.username, account_id=event.account_id, ip=event.ip, detail_json=event.detail))

    def list_auth_events(self, *, limit: int = 200, kind: str | None = None, username: str | None = None, since: datetime | None = None) -> list[AuthEvent]:
        stmt = select(auth_events_table).order_by(auth_events_table.c.occurred_at.desc(), auth_events_table.c.id.desc()).limit(limit)
        if kind:
            stmt = stmt.where(auth_events_table.c.kind == kind)
        if username:
            stmt = stmt.where(auth_events_table.c.username == username)
        if since:
            stmt = stmt.where(auth_events_table.c.occurred_at >= since)
        with self.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
        return [AuthEvent(id=r["id"], occurred_at=r["occurred_at"], kind=r["kind"], username=r["username"], account_id=r["account_id"], ip=r["ip"], detail=r["detail_json"] or {}) for r in rows]

    def count_auth_events(self, *, kinds: Sequence[str], since: datetime, username: str | None = None, ip: str | None = None) -> int:
        stmt = select(func.count()).select_from(auth_events_table).where(auth_events_table.c.kind.in_(list(kinds)), auth_events_table.c.occurred_at >= since)
        if username is not None:
            stmt = stmt.where(auth_events_table.c.username == username)
        if ip is not None:
            stmt = stmt.where(auth_events_table.c.ip == ip)
        with self.engine.connect() as connection:
            return connection.execute(stmt).scalar_one()

    def last_auth_event_time(self, *, kinds: Sequence[str], username: str) -> datetime | None:
        stmt = select(func.max(auth_events_table.c.occurred_at)).where(auth_events_table.c.kind.in_(list(kinds)), auth_events_table.c.username == username)
        with self.engine.connect() as connection:
            value = connection.execute(stmt).scalar_one_or_none()
        # Aggregates bypass the column type on SQLite; normalize to aware UTC.
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        return value.replace(tzinfo=UTC_TZ) if value is not None and value.tzinfo is None else value

    # ------------------------------------------------------------------ row mappers

    def _count(self, table: Table) -> int:
        with self.engine.connect() as connection:
            return connection.execute(select(func.count()).select_from(table)).scalar_one()

    def _row_to_credential(self, r: RowMapping) -> Credential:
        return Credential(credential_id=r["credential_id"], account_id=r["account_id"], kind=r["kind"], label=r["label"], secret_hash=r["secret_hash"], scopes=r["scopes_json"] or [], created_at=r["created_at"], last_used_at=r["last_used_at"], expires_at=r["expires_at"], revoked_at=r["revoked_at"], carddav_profile=r["carddav_profile"], carddav_write=bool(r.get("carddav_write")), feed_tag=r.get("feed_tag"))

    def _row_to_conflict(self, r: RowMapping) -> Conflict:
        return Conflict(conflict_id=r["conflict_id"], field=r["field_name"], values=r["values_json"] or [], value_sources=r["value_sources_json"] or [], reason=r["reason"], winner_source=r["winner_source"], status=r["status"], resolution_note=r["resolution_note"], resolved_at=r["resolved_at"], resolved_by=r["resolved_by"])

    def _row_to_sync_run(self, row: RowMapping) -> SyncRun:
        return SyncRun(sync_run_id=row["sync_run_id"], source_system=row["source_system"], direction=row["direction"], started_at=row["started_at"], completed_at=row["completed_at"], status=row["status"], cursor=row["cursor"], delta_token=row["delta_token"], records_seen=row["records_seen"], records_created=row["records_created"], records_updated=row["records_updated"], records_conflicted=row["records_conflicted"], records_tombstoned=row["records_tombstoned"], error_summary=row["error_summary"], config=row["config_json"] or {})

    def _row_to_sync_run_item(self, row: RowMapping) -> SyncRunItem:
        return SyncRunItem(item_id=row["item_id"], sync_run_id=row["sync_run_id"], source_record_id=row["source_record_id"], contact_id=row["contact_id"], status=row["status"], action=row["action"], detail=row["detail_json"] or {}, created_at=row["created_at"])

    def _row_to_sync_job(self, row: RowMapping) -> SyncJob:
        return SyncJob(job_id=row["job_id"], name=row["name"], source_system=row["source_system"], direction=row["direction"], enabled=bool(row["enabled"]), schedule_minutes=row["schedule_minutes"], config=row["config_json"] or {}, last_run_at=row["last_run_at"], next_run_at=row["next_run_at"], locked_at=row["locked_at"], lease_expires_at=row["lease_expires_at"], locked_by=row["locked_by"], attempts=row["attempts"], max_attempts=row["max_attempts"], last_error=row["last_error"], created_at=row["created_at"], updated_at=row["updated_at"], state=row["state_json"] or {})

    def _row_to_sync_job_run(self, row: RowMapping) -> SyncJobRun:
        return SyncJobRun(job_run_id=row["job_run_id"], job_id=row["job_id"], sync_run_id=row["sync_run_id"], started_at=row["started_at"], completed_at=row["completed_at"], status=row["status"], trigger=row["trigger"], records_seen=row["records_seen"], records_changed=row["records_changed"], error_summary=row["error_summary"], metadata=row["metadata_json"] or {})

    def _row_to_review(self, row: RowMapping) -> ReviewQueueItem:
        return ReviewQueueItem(review_id=row["review_id"], review_type=row["review_type"], state=row["state"], reason=row["reason"], related_contact_ids=row["related_contact_ids_json"] or [], related_conflict_id=row["related_conflict_id"], related_sync_run_id=row["related_sync_run_id"], chosen_action=row["chosen_action"], actor=row["actor"], resolution_note=row["resolution_note"], payload=row["payload_json"] or {}, created_at=row["created_at"], updated_at=row["updated_at"], resolved_at=row["resolved_at"])

    def _row_to_account(self, row: RowMapping) -> AccountConfig:
        return AccountConfig(account_id=row["account_id"], tenant_id=row["tenant_id"], provider=row["provider"], username=row["username"], auth_mode=row["auth_mode"], secret_ref=row["secret_ref"], secret_value=row["secret_value"], scopes=row["scopes_json"] or [], metadata=row["metadata_json"] or {}, created_at=row["created_at"], updated_at=row["updated_at"])


def _aware(value) -> datetime:
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return value if value.tzinfo else value.replace(tzinfo=UTC_TZ)
