"""Linked relationships and the network graph.

A contact's relationships are text ("Jane Doe", label "spouse") because that is what vCard
`RELATED`, Apple's related names and Google relations hold, and it keeps syncing unchanged. A
**link** says which Weaver contact that text means. Links live in `relationship_links`, apart from
the synced item: they are Weaver-only, a re-import of the card can't drop them, and nothing
about them is written to a device or a remote.

- **Suggestions.** An unlinked relationship whose text is exactly one active contact's display
  name (ignoring case) is offered as "Link to …?". Nothing is linked automatically.
- **Reciprocal display.** If A's card says B is A's "spouse" and links it, B's page shows A as
  "spouse of" B, inverted where the label has an inverse (parent ↔ child, manager ↔ report …).
  Nothing is written to B's card.
- **Merges** move links to the merged contact and unmerge gives them back (activity_store).
- **The graph** joins contacts by links and by interactions they shared.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import Field
from sqlalchemy import and_, delete, func, insert, select

from app.core.storage import ContactStore
from app.db.tables import contacts_table, interaction_contacts_table, relationship_links_table
from app.schemas.base import Schema
from app.schemas.contact import Contact, Provenance, Relationship
from app.services.editing import ContactEditService, ContactPatch, Editor, ItemInput, ListEdit
from app.services.profile_fields import is_deceased
from app.services.values import value_key

# A relationship label, and what the other person is from their side. Labels not listed read as
# "<label> of" (a colleague of, a friend of): symmetric ones are listed as themselves.
INVERSE = {
    "spouse": "spouse", "partner": "partner", "husband": "spouse", "wife": "spouse", "domestic partner": "domestic partner",
    "sibling": "sibling", "brother": "sibling", "sister": "sibling", "friend": "friend", "colleague": "colleague",
    "co-worker": "co-worker", "coworker": "coworker", "cousin": "cousin", "neighbor": "neighbor", "neighbour": "neighbour", "roommate": "roommate",
    "parent": "child", "mother": "child", "father": "child", "child": "parent", "son": "parent", "daughter": "parent",
    "grandparent": "grandchild", "grandmother": "grandchild", "grandfather": "grandchild", "grandchild": "grandparent",
    "aunt": "niece or nephew", "uncle": "niece or nephew", "niece": "aunt or uncle", "nephew": "aunt or uncle",
    "manager": "report", "boss": "report", "report": "manager", "assistant": "assisted by", "mentor": "mentee", "mentee": "mentor",
    "teacher": "student", "student": "teacher", "doctor": "patient", "patient": "doctor",
}
MAX_GRAPH_NODES = 1000


def inverse_label(label: str | None) -> str:
    """What a contact is to the person whose card names them with `label`."""
    if not label:
        return "related to"
    folded = label.strip().lower()
    return INVERSE.get(folded, f"{label.strip()} of")


def rel_key(item: Relationship) -> str:
    return json.dumps(list(value_key("relationships", item)))


class RelationshipError(ValueError):
    """422: the link can't be made (no such relationship, the contact itself, …)."""


class LinkedContact(Schema):
    contact_id: str
    display_name: str | None = None
    deceased: bool = False


class RelationshipView(Schema):
    index: int = Field(description="The relationship's position in the contact's `relationships`.")
    value: str
    label: str | None = None
    linked: LinkedContact | None = Field(default=None, description="The contact this relationship is linked to.")
    suggestion: LinkedContact | None = Field(default=None, description="The one active contact whose name is this text, when unlinked.")


class ReciprocalView(Schema):
    contact: LinkedContact
    label: str = Field(description="What that contact is to this one, e.g. `spouse`, `child` or `colleague of`.")
    their_label: str | None = Field(default=None, description="The label on their card.")


class Relationships(Schema):
    relationships: list[RelationshipView]
    reciprocal: list[ReciprocalView] = Field(description="Contacts whose cards link to this one (not written to this card).")


class LinkRequest(Schema):
    value: str = Field(description="The relationship's text, as on the contact.")
    label: str | None = None
    target_id: str


class UnlinkRequest(Schema):
    value: str
    label: str | None = None


class AddRelationshipRequest(Schema):
    target_id: str = Field(description="The contact to add as a relationship; their name becomes the text.")
    label: str | None = Field(default=None, max_length=200)


class GraphNode(Schema):
    id: str
    name: str | None = None
    tags: list[str] = Field(default_factory=list)
    deceased: bool = False
    degree: int = 0
    is_self: bool = Field(default=False, description="The contact that is you; the console pins it in the middle")
    has_photo: bool = Field(default=False, description="`GET /contacts/{id}/photo` has the image, unless it's one browsers can't show")


class GraphEdge(Schema):
    source: str
    target: str
    kind: str = Field(description="`relationship` (a link; `label` is the source card's) or `interaction` (`weight` interactions together).")
    label: str | None = None
    weight: int = 1


class Graph(Schema):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    total_nodes: int = Field(description="Nodes before the cap.")
    truncated: bool = False


class RelationshipService:
    def __init__(self, store: ContactStore, edits: ContactEditService) -> None:
        self.store = store
        self.edits = edits

    # ------------------------------------------------------------------ reading

    def _contact(self, contact_id: str) -> Contact:
        contact = self.store.get(contact_id)
        if contact is None:
            raise LookupError(f"Contact not found: {contact_id}")
        return contact

    def _active(self, contact_ids: set[str]) -> dict[str, Contact]:
        return {cid: c for cid, c in self.store.get_many(contact_ids, children=False).items() if c.retention_state == "active"}

    def _by_name(self, names: set[str]) -> dict[str, list[tuple[str, str | None]]]:
        """Folded display name -> active contacts with it."""
        if not names:
            return {}
        t = contacts_table
        found: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
        with self.store._connect() as connection:
            for cid, name in connection.execute(select(t.c.contact_id, t.c.display_name).where(t.c.retention_state == "active", func.lower(t.c.display_name).in_(names))).all():
                found[(name or "").lower()].append((cid, name))
        return found

    def view(self, contact_id: str) -> Relationships:
        contact = self._contact(contact_id)
        rl = relationship_links_table
        with self.store._connect() as connection:
            outgoing = connection.execute(select(rl).where(rl.c.contact_id == contact.contact_id)).mappings().all()
            incoming = connection.execute(select(rl).where(rl.c.target_id == contact.contact_id, rl.c.contact_id != contact.contact_id)).mappings().all()
        links = {row["rel_key"]: row["target_id"] for row in outgoing if row["target_id"] != contact.contact_id}
        people = self._active({*links.values(), *(row["contact_id"] for row in incoming)})
        names = self._by_name({r.value.strip().lower() for r in contact.relationships if rel_key(r) not in links})
        items = []
        for index, item in enumerate(contact.relationships):
            target = people.get(links.get(rel_key(item), ""))
            suggestion = None
            if target is None:
                matches = [m for m in names.get(item.value.strip().lower(), []) if m[0] != contact.contact_id]
                if len(matches) == 1:
                    suggestion = LinkedContact(contact_id=matches[0][0], display_name=matches[0][1])
            items.append(RelationshipView(index=index, value=item.value, label=item.label, linked=_ref(target) if target else None, suggestion=suggestion))
        reciprocal = []
        for row in incoming:
            other = people.get(row["contact_id"])
            # Their link counts only while their card still has the relationship it was made for.
            if other is not None and any(rel_key(r) == row["rel_key"] for r in other.relationships):
                reciprocal.append(ReciprocalView(contact=_ref(other), label=inverse_label(row["label"]), their_label=row["label"]))
        reciprocal.sort(key=lambda r: ((r.contact.display_name or "").casefold(), r.label))
        return Relationships(relationships=items, reciprocal=reciprocal)

    # ------------------------------------------------------------------ writing

    def _find(self, contact: Contact, value: str, label: str | None) -> Relationship:
        probe = Relationship(value=value, label=label, provenance=_probe())
        key = rel_key(probe)
        item = next((r for r in contact.relationships if rel_key(r) == key), None)
        if item is None:
            raise RelationshipError(f"{contact.display_name or 'This contact'} has no relationship {value!r}" + (f" ({label})" if label else ""))
        return item

    def link(self, contact_id: str, request: LinkRequest, created_by: str) -> Relationships:
        contact = self._contact(contact_id)
        if contact.retention_state != "active":
            raise RelationshipError("Only active contacts' relationships can be linked")
        item = self._find(contact, request.value, request.label)
        target = self.store.get(request.target_id)
        if target is not None and target.retention_state == "merged" and target.merged_into:
            target = self.store.get(target.merged_into)
        if target is None or target.retention_state != "active":
            raise RelationshipError("Link to an active contact")
        if target.contact_id == contact.contact_id:
            raise RelationshipError("A contact can't be linked to itself")
        rl = relationship_links_table
        with self.store._connect() as connection:
            connection.execute(delete(rl).where(rl.c.contact_id == contact.contact_id, rl.c.rel_key == rel_key(item)))
            connection.execute(insert(rl).values(link_id=str(uuid4()), contact_id=contact.contact_id, rel_key=rel_key(item), label=item.label, value=item.value, target_id=target.contact_id, created_at=datetime.now(UTC), created_by=created_by))
        return self.view(contact.contact_id)

    def unlink(self, contact_id: str, request: UnlinkRequest) -> Relationships:
        contact = self._contact(contact_id)
        probe = Relationship(value=request.value, label=request.label, provenance=_probe())
        rl = relationship_links_table
        with self.store._connect() as connection:
            connection.execute(delete(rl).where(rl.c.contact_id == contact.contact_id, rl.c.rel_key == rel_key(probe)))
        return self.view(contact.contact_id)

    def add(self, contact_id: str, request: AddRelationshipRequest, editor: Editor) -> Relationships:
        """Add a relationship naming another contact, and link it: one step from a contact picker."""
        contact = self._contact(contact_id)
        target = self.store.get(request.target_id)
        if target is None or target.retention_state != "active":
            raise RelationshipError("Pick an active contact")
        if target.contact_id == contact.contact_id:
            raise RelationshipError("A contact can't be related to itself")
        name = target.display_name or target.contact_id
        label = (request.label or "").strip() or None
        probe = Relationship(value=name, label=label, provenance=_probe())
        if not any(rel_key(r) == rel_key(probe) for r in contact.relationships):
            patch = ContactPatch(lists=[ListEdit(field="relationships", op="add", item=ItemInput(value=name, label=label))])
            self.edits.edit(contact.contact_id, patch, editor, contact.sync_seq)
        return self.link(contact.contact_id, LinkRequest(value=name, label=label, target_id=target.contact_id), editor.actor)

    # ------------------------------------------------------------------ graph

    def graph(self, *, tag: str | None = None, limit: int = 300, include_interactions: bool = True) -> Graph:
        """Contacts joined by links and shared interactions. With `tag`, only contacts with that
        tag, and you (the self contact) whether you have it or not; otherwise every contact with at least one edge. The best-connected `limit` nodes are kept."""
        contacts = {c.contact_id: c for c in self.store.list_bare()}
        me = self.store.self_contact_id()
        if tag:
            folded = tag.casefold()
            tagged = {cid for cid, c in contacts.items() if any(t.casefold() == folded for t in c.tags)}
            contacts = {cid: c for cid, c in contacts.items() if cid in tagged or (tagged and cid == me)}
        edges: list[GraphEdge] = []
        rl, ic = relationship_links_table, interaction_contacts_table
        with self.store._connect() as connection:
            for source, target, label, key in connection.execute(select(rl.c.contact_id, rl.c.target_id, rl.c.label, rl.c.rel_key)).all():
                card = contacts.get(source)
                if source != target and card is not None and target in contacts and any(rel_key(r) == key for r in card.relationships):
                    edges.append(GraphEdge(source=source, target=target, kind="relationship", label=label))
            if include_interactions:
                a, b = ic.alias("a"), ic.alias("b")
                pairs = select(a.c.contact_id, b.c.contact_id, func.count()).join(b, and_(a.c.interaction_id == b.c.interaction_id, a.c.contact_id < b.c.contact_id)).group_by(a.c.contact_id, b.c.contact_id)
                for left, right, count in connection.execute(pairs).all():
                    if left in contacts and right in contacts:
                        edges.append(GraphEdge(source=left, target=right, kind="interaction", weight=count))
        degree: Counter[str] = Counter()
        for edge in edges:
            degree[edge.source] += edge.weight if edge.kind == "interaction" else 1
            degree[edge.target] += edge.weight if edge.kind == "interaction" else 1
        candidates = list(contacts) if tag else list(degree)
        if me and me in contacts and me not in candidates and degree:
            candidates.append(me)  # the anchor is always drawn once anyone is
        candidates.sort(key=lambda cid: (cid != me, -degree[cid], (contacts[cid].display_name or "").casefold(), cid))
        kept = set(candidates[: max(1, min(limit, MAX_GRAPH_NODES))])
        pictured = self.store.contact_ids_with_photos()
        nodes = [GraphNode(id=cid, name=contacts[cid].display_name, tags=contacts[cid].tags, deceased=is_deceased(contacts[cid]), degree=degree[cid], is_self=cid == me, has_photo=cid in pictured) for cid in candidates if cid in kept]
        return Graph(nodes=nodes, edges=[e for e in edges if e.source in kept and e.target in kept], total_nodes=len(candidates), truncated=len(candidates) > len(kept))


def _ref(contact: Contact) -> LinkedContact:
    return LinkedContact(contact_id=contact.contact_id, display_name=contact.display_name, deceased=is_deceased(contact))


def _probe() -> Provenance:
    """Provenance for a Relationship built only to compute its key."""
    return Provenance(source="probe", source_record_id="probe", source_field="relationships", imported_at=datetime.now(UTC))
