"""Linked relationships and the network graph. Links are Weaver-only."""

from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import ServicesDep, WritePrincipal, require_read, require_write
from app.core.storage import StaleWrite
from app.services.editing import MANUAL, EditError, NotEditable
from app.services.relationships import (
    MAX_GRAPH_NODES,
    AddRelationshipRequest,
    Graph,
    LinkRequest,
    RelationshipError,
    Relationships,
    UnlinkRequest,
)

read_router = APIRouter(tags=["relationships"], dependencies=[Depends(require_read)])
write_router = APIRouter(tags=["relationships"], dependencies=[Depends(require_write)])


def _errors(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RelationshipError, EditError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (NotEditable, StaleWrite) as exc:
        raise HTTPException(status_code=409, detail=str(exc) or "The contact changed; try again") from exc


@read_router.get("/contacts/{contact_id}/relationships", response_model=Relationships)
def relationships(contact_id: str, svc: ServicesDep) -> Relationships:
    """The contact's relationships with their links and link suggestions, and the contacts whose
    cards link to this one (`reciprocal`, with the label inverted: parent ↔ child, …)."""
    return _errors(lambda: svc.relationships.view(contact_id))


@write_router.put("/contacts/{contact_id}/relationships/link", response_model=Relationships)
def link_relationship(contact_id: str, body: LinkRequest, svc: ServicesDep, principal: WritePrincipal) -> Relationships:
    """Link one of the contact's relationships (by its text and label) to another contact. The
    card doesn't change; the link never syncs out."""
    return _errors(lambda: svc.relationships.link(contact_id, body, principal.username))


@write_router.post("/contacts/{contact_id}/relationships/unlink", response_model=Relationships)
def unlink_relationship(contact_id: str, body: UnlinkRequest, svc: ServicesDep) -> Relationships:
    """Remove a link (the relationship's text stays on the card)."""
    return _errors(lambda: svc.relationships.unlink(contact_id, body))


@write_router.post("/contacts/{contact_id}/relationships", response_model=Relationships, status_code=201)
def add_relationship(contact_id: str, body: AddRelationshipRequest, svc: ServicesDep, principal: WritePrincipal) -> Relationships:
    """Add a relationship to another contact (their name becomes the text, which syncs like any
    relationship) and link it."""
    return _errors(lambda: svc.relationships.add(contact_id, body, replace(MANUAL, actor=principal.username)))


@read_router.get("/graph", response_model=Graph)
def graph(svc: ServicesDep, tag: str | None = None, limit: int = Query(default=300, ge=1, le=MAX_GRAPH_NODES), interactions: bool = True) -> Graph:
    """Contacts joined by linked relationships and by interactions they shared (weighted by how
    many). With `tag`, only contacts with that tag, plus you (the self contact); otherwise everyone with at least one edge. The
    best-connected `limit` contacts are kept (`truncated` says if some were left out)."""
    return svc.relationships.graph(tag=tag, limit=limit, include_interactions=interactions)
