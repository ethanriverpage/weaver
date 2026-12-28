"""The agent API's view of contacts: compact, LLM-friendly, and safe to hand to a model.

A compact contact has no raw fields, provenance, photos or sync bookkeeping: just what a person
would want to know, with labels in plain words and dates as ISO strings.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.core.identifiers import fold
from app.core.storage import ContactStore
from app.schemas.activity import Interaction, JournalCreate, JournalEntry
from app.schemas.contact import Address, Contact, Provenance
from app.services.activity import ActivityService
from app.services.profile_fields import is_deceased

AGENT_SOURCE = "agent"
RECENT_INTERACTIONS = 20
RECENT_TIMELINE = 20


class AgentService:
    def __init__(self, store: ContactStore, activity: ActivityService) -> None:
        self.store = store
        self.activity = activity

    def resolve(self, contact_id: str) -> Contact | None:
        """The contact behind an id now: a merged id leads to the contact it was merged into, and
        `me` is the self contact."""
        if contact_id == "me":
            contact_id = self.store.self_contact_id() or ""
        contact = self.store.get(contact_id)
        seen: set[str] = set()
        while contact is not None and contact.retention_state == "merged" and contact.merged_into and contact.contact_id not in seen:
            seen.add(contact.contact_id)
            contact = self.store.get(contact.merged_into)
        return contact if contact is not None and contact.retention_state == "active" else None

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Best matches first: exact name, then name prefix, then a name word, then anything else."""
        candidates = self.store.list(query, limit=max(limit * 5, 50))
        needle = fold(query.strip())

        def rank(contact: Contact) -> tuple[int, str]:
            name = fold(contact.display_name or "")
            if name == needle:
                score = 0
            elif name.startswith(needle):
                score = 1
            elif any(word.startswith(needle) for word in name.split()):
                score = 2
            else:
                score = 3
            return score, name

        return [summary(c) for c in sorted(candidates, key=rank)[:limit]]

    def add_note(self, contact: Contact, text: str, author: str) -> JournalEntry:
        """A note from an agent is a journal entry about the contact: it stays in Weaver and
        is never written to the vCard NOTE."""
        return self.activity.add_entry(JournalCreate(body=text), author=author, contact_ids=[contact.contact_id])

    def seen_together(self, contact: Contact, limit: int = 25) -> list[dict[str, Any]]:
        """Who shared logged interactions with this contact, most often first."""
        times: Counter[str] = Counter()
        last: dict[str, str] = {}
        for item in self.activity.activity.list_interactions(contact_id=contact.contact_id):  # newest first
            for cid in item.contact_ids:
                if cid != contact.contact_id:
                    times[cid] += 1
                    last.setdefault(cid, item.occurred_at.isoformat())
        people = {cid: c for cid, c in self.store.get_many(times, children=False).items() if c.retention_state == "active"}
        return [{"contact_id": cid, "name": people[cid].display_name, "times": n, "last": last[cid]} for cid, n in times.most_common() if cid in people][:limit]

    def compact(self, contact: Contact) -> dict[str, Any]:
        interactions = self.activity.activity.list_interactions(contact_id=contact.contact_id, limit=RECENT_TIMELINE)
        entries, _ = self.activity.activity.list_entries(contact_id=contact.contact_id, limit=RECENT_TIMELINE)
        view = compact(contact, interactions, entries)
        if contact.contact_id == self.store.self_contact_id():
            view["is_you"] = True  # the self contact; `me` reads it
        return view


def summary(contact: Contact) -> dict[str, Any]:
    """One search result."""
    return _clean({
        "contact_id": contact.contact_id,
        "name": contact.display_name,
        "company": contact.organization.company,
        "title": contact.organization.title,
        "emails": [e.value for e in contact.emails],
        "phones": [p.value for p in contact.phones],
        "tags": contact.tags,
    })


def compact(contact: Contact, interactions: list[Interaction] = (), entries: list[JournalEntry] = ()) -> dict[str, Any]:
    """`interactions` and `entries`: the most recent, newest first."""
    n, org = contact.name, contact.organization
    timeline = sorted([*(_interaction_item(i) for i in interactions), *(_journal_item(e) for e in entries)], key=lambda item: item["at"], reverse=True)[:RECENT_TIMELINE]
    return _clean({
        "contact_id": contact.contact_id,
        "name": contact.display_name,
        "name_parts": {"prefix": n.prefix, "first": n.first, "middle": n.middle, "last": n.last, "suffix": n.suffix},
        "nickname": contact.nickname,
        "kind": "organization" if contact.kind == "org" else None,
        "organization": {"company": org.company, "department": org.department, "title": org.title},
        "emails": [_labeled(e.label, e.value) for e in contact.emails],
        "phones": [_labeled(p.label, p.value) for p in contact.phones],
        "addresses": [_labeled(a.label, one_line(a)) for a in contact.addresses],
        "websites": [_labeled(u.label, u.value) for u in contact.urls],
        "dates": [_labeled(e.label or e.kind.replace("_", " "), e.value) for e in contact.events],
        "relationships": [_labeled(r.label, r.value) for r in contact.relationships],
        "social": [_labeled(h.service or h.label, h.value) for h in [*contact.social_profiles, *contact.im_handles]],
        "tags": contact.tags,
        "gender": contact.gender,
        "deceased": True if is_deceased(contact) else None,
        "archived": True if contact.archived_at else None,
        "how_we_met": contact.how_we_met,
        "food_preferences": contact.food_preferences,
        "past_jobs": [_clean({"company": j.company, "title": j.title, "department": j.department, "from": j.start, "to": j.end}) for j in contact.past_organizations],
        "custom_fields": [{"key": f.key, "value": f.value} for f in contact.custom_fields],
        "notes": [{"text": note.value, "source": _source(note.provenance), "added": note.provenance.imported_at.date().isoformat()} for note in contact.notes],
        "recent_interactions": [{"kind": i.kind, "summary": i.summary or i.title, "occurred_at": i.occurred_at.isoformat(), "logged_by": i.logged_by} for i in reversed(interactions[:RECENT_INTERACTIONS])],
        "timeline": timeline,
        "last_interaction_at": contact.last_interaction_at.isoformat() if contact.last_interaction_at else None,
        "updated_at": contact.updated_at.isoformat(),
        "keep_in_touch_days": contact.keep_in_touch_days,
        "etag": f'"{contact.sync_seq}"',
    })


def _interaction_item(i: Interaction) -> dict[str, Any]:
    return {"type": "interaction", "at": i.occurred_at.isoformat(), "kind": i.kind, "title": i.title, "summary": i.summary, "location": i.location, "people": len(i.contact_ids) if len(i.contact_ids) > 1 else None, "logged_by": i.logged_by, "source": i.source if i.source.startswith("calendar:") else None, "interaction_id": i.interaction_id}


def _journal_item(e: JournalEntry) -> dict[str, Any]:
    return {"type": "journal", "at": e.occurred_at.isoformat(), "text": e.body, "author": e.author, "entry_id": e.entry_id}


def one_line(address: Address) -> str:
    return ", ".join(p.replace("\n", ", ") for p in (address.po_box, address.extended, address.street, address.city, address.region, address.postal_code, address.country) if p)


def _labeled(label: str | None, value: str) -> dict[str, str]:
    return {"label": label, "value": value} if label else {"value": value}


def _source(provenance: Provenance) -> str:
    return {"apple_icloud": "iCloud", "carddav": "CardDAV", "microsoft_365": "Outlook", "google": "Google", "google_people": "Google", "manual": "Weaver", AGENT_SOURCE: f"agent ({provenance.source_record_id})"}.get(provenance.source, provenance.source)


def _clean(value: Any) -> Any:
    """Drop empty values so the model reads only what's there."""
    if isinstance(value, dict):
        cleaned = {k: _clean(v) for k, v in value.items()}
        return {k: v for k, v in cleaned.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_clean(v) for v in value if v not in (None, "", [], {})]
    return value
