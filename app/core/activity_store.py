"""Persistence for interactions and journal entries.

Every write refreshes the denormalized columns of the contacts it touches (`activity_text` for
search, `last_interaction_at`) in the same transaction. Those writes never bump `sync_seq` or
`updated_at`: interactions and journal entries don't sync to devices, so a CardDAV client has
nothing new to fetch.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, and_, delete, func, insert, select, update

from app.core import webhook_outbox as outbox
from app.core.identifiers import activity_text, fold
from app.db.tables import (
    contacts_table,
    interaction_contacts_table,
    interactions_table,
    journal_contacts_table,
    journal_entries_table,
    relationship_links_table,
    reminders_table,
)
from app.schemas.activity import Interaction, JournalEntry

if TYPE_CHECKING:
    from app.core.storage import ContactStore

LINKS = {"interactions": (interaction_contacts_table, "interaction_id"), "journal": (journal_contacts_table, "entry_id")}


def contact_links(connection: Connection, contact_ids: Iterable[str]) -> dict[str, dict[str, list[str]]]:
    """contact_id -> {"interactions": [...], "journal": [...], "reminders": [...], "relationships_from":
    [...], "relationships_to": [...]}, for a merge snapshot. The last two are relationship links
    the contact holds, and links pointing at it."""
    ids = list(dict.fromkeys(contact_ids))
    result: dict[str, dict[str, list[str]]] = {cid: {"interactions": [], "journal": [], "reminders": [], "relationships_from": [], "relationships_to": []} for cid in ids}
    for kind, (table, key) in LINKS.items():
        for item_id, cid in connection.execute(select(table.c[key], table.c.contact_id).where(table.c.contact_id.in_(ids)).order_by(table.c[key])).all():
            result[cid][kind].append(item_id)
    r = reminders_table
    for reminder_id, cid in connection.execute(select(r.c.reminder_id, r.c.contact_id).where(r.c.contact_id.in_(ids)).order_by(r.c.reminder_id)).all():
        result[cid]["reminders"].append(reminder_id)
    rl = relationship_links_table
    for link_id, cid in connection.execute(select(rl.c.link_id, rl.c.contact_id).where(rl.c.contact_id.in_(ids)).order_by(rl.c.link_id)).all():
        result[cid]["relationships_from"].append(link_id)
    for link_id, cid in connection.execute(select(rl.c.link_id, rl.c.target_id).where(rl.c.target_id.in_(ids)).order_by(rl.c.link_id)).all():
        result[cid]["relationships_to"].append(link_id)
    return result


def move_links(connection: Connection, from_ids: Iterable[str], to_id: str) -> None:
    """Hand every interaction and entry of `from_ids` to `to_id` (a merge)."""
    sources = [cid for cid in from_ids if cid != to_id]
    for table, key in LINKS.values():
        have = set(connection.execute(select(table.c[key]).where(table.c.contact_id == to_id)).scalars())
        incoming = set(connection.execute(select(table.c[key]).where(table.c.contact_id.in_(sources))).scalars())
        connection.execute(delete(table).where(table.c.contact_id.in_(sources)))
        if incoming - have:
            connection.execute(insert(table), [{key: item_id, "contact_id": to_id} for item_id in sorted(incoming - have)])
    connection.execute(update(reminders_table).where(reminders_table.c.contact_id.in_(sources)).values(contact_id=to_id))
    # Relationship links: the merged contact holds the losers' links, and links that pointed
    # at a loser point at it. A link from the winner to a loser becomes a self-link, which views
    # skip; unmerge gives it its target back.
    rl = relationship_links_table
    connection.execute(update(rl).where(rl.c.contact_id.in_(sources)).values(contact_id=to_id))
    connection.execute(update(rl).where(rl.c.target_id.in_(sources)).values(target_id=to_id))
    refresh(connection, [*sources, to_id])


def restore_links(connection: Connection, links: dict[str, dict[str, list[str]]]) -> None:
    """Undo `move_links`: each contact gets back what it had at the merge. Items logged on the
    merged contact since stay there; items deleted since stay deleted."""
    for kind, (table, key) in LINKS.items():
        items = interactions_table if kind == "interactions" else journal_entries_table
        listed = {item_id for entry in links.values() for item_id in entry.get(kind, [])}
        alive = set(connection.execute(select(items.c[key]).where(items.c[key].in_(listed))).scalars()) if listed else set()
        for cid, entry in links.items():
            own = set(entry.get(kind, []))
            # Taken over by the merge but not this contact's before it: give it back.
            connection.execute(delete(table).where(table.c.contact_id == cid, table.c[key].in_(listed - own)))
            have = set(connection.execute(select(table.c[key]).where(table.c.contact_id == cid)).scalars())
            missing = (own & alive) - have
            if missing:
                connection.execute(insert(table), [{key: item_id, "contact_id": cid} for item_id in sorted(missing)])
    rl = relationship_links_table
    for cid, entry in links.items():
        if entry.get("reminders"):
            connection.execute(update(reminders_table).where(reminders_table.c.reminder_id.in_(entry["reminders"])).values(contact_id=cid))
        if entry.get("relationships_from"):
            connection.execute(update(rl).where(rl.c.link_id.in_(entry["relationships_from"])).values(contact_id=cid))
        if entry.get("relationships_to"):
            connection.execute(update(rl).where(rl.c.link_id.in_(entry["relationships_to"])).values(target_id=cid))
    refresh(connection, links.keys())


def forget_contact(connection: Connection, contact_id: str) -> None:
    """A hard-deleted contact drops out of its interactions and entries (they stay), and its
    relationship links go."""
    for table, _ in LINKS.values():
        connection.execute(delete(table).where(table.c.contact_id == contact_id))
    rl = relationship_links_table
    connection.execute(delete(rl).where((rl.c.contact_id == contact_id) | (rl.c.target_id == contact_id)))


def refresh(connection: Connection, contact_ids: Iterable[str]) -> None:
    """Recompute `activity_text` and `last_interaction_at` for these contacts."""
    ids = list(dict.fromkeys(contact_ids))
    if not ids:
        return
    texts: dict[str, list[str | None]] = defaultdict(list)
    latest: dict[str, datetime] = {}
    i, ic = interactions_table, interaction_contacts_table
    for row in connection.execute(select(ic.c.contact_id, i.c.title, i.c.summary, i.c.location, i.c.occurred_at).join(i, i.c.interaction_id == ic.c.interaction_id).where(ic.c.contact_id.in_(ids))).mappings():
        texts[row["contact_id"]] += [row["title"], row["summary"], row["location"]]
        if row["contact_id"] not in latest or row["occurred_at"] > latest[row["contact_id"]]:
            latest[row["contact_id"]] = row["occurred_at"]
    j, jc = journal_entries_table, journal_contacts_table
    for cid, body in connection.execute(select(jc.c.contact_id, j.c.body).join(j, j.c.entry_id == jc.c.entry_id).where(jc.c.contact_id.in_(ids))).all():
        texts[cid].append(body)
    for cid in ids:
        connection.execute(update(contacts_table).where(contacts_table.c.contact_id == cid).values(activity_text=activity_text(texts.get(cid, [])), last_interaction_at=latest.get(cid)))


class ActivityStore:
    def __init__(self, store: ContactStore) -> None:
        self.store = store

    # ------------------------------------------------------------------ interactions

    def save_interaction(self, interaction: Interaction, previous_contact_ids: Iterable[str] = ()) -> Interaction:
        values = interaction.model_dump(exclude={"contact_ids"})
        with self.store._connect() as connection:
            new = connection.execute(select(interactions_table.c.interaction_id).where(interactions_table.c.interaction_id == interaction.interaction_id)).first() is None
            self.store._upsert(connection, interactions_table, values, ["interaction_id"])
            if new:  # webhook: the kind, title and time, never the summary
                outbox.emit(connection, "interaction.logged", {"interaction_id": interaction.interaction_id, "kind": interaction.kind, "title": interaction.title, "occurred_at": interaction.occurred_at.isoformat(), "contact_ids": interaction.contact_ids})
            self._relink(connection, interaction_contacts_table, "interaction_id", interaction.interaction_id, interaction.contact_ids)
            refresh(connection, [*previous_contact_ids, *interaction.contact_ids])
        return interaction

    def delete_interaction(self, interaction: Interaction) -> None:
        with self.store._connect() as connection:
            connection.execute(delete(interaction_contacts_table).where(interaction_contacts_table.c.interaction_id == interaction.interaction_id))
            connection.execute(delete(interactions_table).where(interactions_table.c.interaction_id == interaction.interaction_id))
            refresh(connection, interaction.contact_ids)

    def get_interaction(self, interaction_id: str) -> Interaction | None:
        found = self.list_interactions(ids=[interaction_id])
        return found[0] if found else None

    def find_interaction(self, source: str, external_id: str) -> Interaction | None:
        stmt = select(interactions_table.c.interaction_id).where(interactions_table.c.source == source, interactions_table.c.external_id == external_id)
        with self.store.engine.connect() as connection:
            interaction_id = connection.execute(stmt).scalar_one_or_none()
        return self.get_interaction(interaction_id) if interaction_id else None

    def list_interactions(self, *, ids: list[str] | None = None, contact_id: str | None = None, since: datetime | None = None, until: datetime | None = None, kind: str | None = None, source: str | None = None, limit: int | None = None, offset: int = 0) -> list[Interaction]:
        """Newest first."""
        i, ic = interactions_table, interaction_contacts_table
        stmt = select(i).order_by(i.c.occurred_at.desc(), i.c.interaction_id.desc())
        if ids is not None:
            stmt = stmt.where(i.c.interaction_id.in_(ids))
        if contact_id:
            stmt = stmt.where(i.c.interaction_id.in_(select(ic.c.interaction_id).where(ic.c.contact_id == contact_id)))
        if since:
            stmt = stmt.where(i.c.occurred_at >= since)
        if until:
            stmt = stmt.where(i.c.occurred_at < until)
        if kind:
            stmt = stmt.where(i.c.kind == kind)
        if source:
            stmt = stmt.where(i.c.source == source)
        if limit is not None:
            stmt = stmt.limit(limit).offset(offset)
        with self.store.engine.connect() as connection:
            rows = connection.execute(stmt).mappings().all()
            people = self._linked(connection, ic, "interaction_id", [r["interaction_id"] for r in rows])
        return [Interaction(**dict(row), contact_ids=people.get(row["interaction_id"], [])) for row in rows]

    # ------------------------------------------------------------------ journal

    def save_entry(self, entry: JournalEntry, previous_contact_ids: Iterable[str] = ()) -> JournalEntry:
        values = entry.model_dump(exclude={"contact_ids"})
        with self.store._connect() as connection:
            new = connection.execute(select(journal_entries_table.c.entry_id).where(journal_entries_table.c.entry_id == entry.entry_id)).first() is None
            self.store._upsert(connection, journal_entries_table, values, ["entry_id"])
            if new:  # webhook: never the entry's text
                outbox.emit(connection, "journal.created", {"entry_id": entry.entry_id, "contact_ids": entry.contact_ids})
            self._relink(connection, journal_contacts_table, "entry_id", entry.entry_id, entry.contact_ids)
            refresh(connection, [*previous_contact_ids, *entry.contact_ids])
        return entry

    def delete_entry(self, entry: JournalEntry) -> None:
        with self.store._connect() as connection:
            connection.execute(delete(journal_contacts_table).where(journal_contacts_table.c.entry_id == entry.entry_id))
            connection.execute(delete(journal_entries_table).where(journal_entries_table.c.entry_id == entry.entry_id))
            refresh(connection, entry.contact_ids)

    def get_entry(self, entry_id: str) -> JournalEntry | None:
        found, _ = self.list_entries(ids=[entry_id])
        return found[0] if found else None

    def list_entries(self, *, ids: list[str] | None = None, contact_id: str | None = None, general: bool = False, query: str | None = None, since: datetime | None = None, until: datetime | None = None, limit: int | None = None, offset: int = 0) -> tuple[list[JournalEntry], int]:
        """Newest first, with the total before paging. `general`: only entries about nobody.
        `query`: every word must appear in the body or in a linked contact's name."""
        j, jc = journal_entries_table, journal_contacts_table
        conditions: list[Any] = []
        if ids is not None:
            conditions.append(j.c.entry_id.in_(ids))
        if contact_id:
            conditions.append(j.c.entry_id.in_(select(jc.c.entry_id).where(jc.c.contact_id == contact_id)))
        if general:
            conditions.append(j.c.entry_id.not_in(select(jc.c.entry_id)))
        if since:
            conditions.append(j.c.occurred_at >= since)
        if until:
            conditions.append(j.c.occurred_at < until)
        with self.store.engine.connect() as connection:
            if query and query.strip():
                conditions.append(j.c.entry_id.in_(self._matching_entries(connection, query)))
            where = and_(*conditions) if conditions else None
            count = select(func.count()).select_from(j)
            stmt = select(j).order_by(j.c.occurred_at.desc(), j.c.entry_id.desc())
            if where is not None:
                count, stmt = count.where(where), stmt.where(where)
            if limit is not None:
                stmt = stmt.limit(limit).offset(offset)
            total = connection.execute(count).scalar_one()
            rows = connection.execute(stmt).mappings().all()
            people = self._linked(connection, jc, "entry_id", [r["entry_id"] for r in rows])
        return [JournalEntry(**dict(row), contact_ids=people.get(row["entry_id"], [])) for row in rows], total

    def _matching_entries(self, connection: Connection, query: str) -> list[str]:
        """Entry ids whose folded body (or linked contact's name) has every word. Done in Python:
        a body's case and accents can't be folded in portable SQL, and a journal is small."""
        words = fold(query).split()
        names: dict[str, list[str]] = defaultdict(list)
        jc = journal_contacts_table
        for entry_id, name in connection.execute(select(jc.c.entry_id, contacts_table.c.display_name).join(contacts_table, contacts_table.c.contact_id == jc.c.contact_id)).all():
            names[entry_id].append(name or "")
        matches = []
        for entry_id, body in connection.execute(select(journal_entries_table.c.entry_id, journal_entries_table.c.body)).all():
            text = fold(" ".join([body, *names.get(entry_id, [])]))
            if all(word in text for word in words):
                matches.append(entry_id)
        return matches

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _relink(connection: Connection, table, key: str, item_id: str, contact_ids: list[str]) -> None:
        connection.execute(delete(table).where(table.c[key] == item_id))
        if contact_ids:
            connection.execute(insert(table), [{key: item_id, "contact_id": cid} for cid in dict.fromkeys(contact_ids)])

    @staticmethod
    def _linked(connection: Connection, table, key: str, item_ids: list[str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = defaultdict(list)
        for start in range(0, len(item_ids), 500):
            chunk = item_ids[start : start + 500]
            for item_id, cid in connection.execute(select(table.c[key], table.c.contact_id).where(table.c[key].in_(chunk)).order_by(table.c[key], table.c.contact_id)).all():
                result[item_id].append(cid)
        return result

