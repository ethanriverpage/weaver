"""Who or what is changing contacts right now, for the contact history.

Every contact write records a version (see `ContactStore`), and a version says where the change came
from. Passing that through every service would touch all of them, so it's ambient: a request, a
sync run or an import says who it is once, and the store reads it when it writes.

A request's `Change` is one object, set by the middleware and filled in by the auth check. Both
matter: FastAPI runs handlers in worker threads with a copy of the context, so a value set in a
dependency wouldn't reach the handler, but a change to the shared object does.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from typing import Any


@dataclass(slots=True)
class Change:
    origin: str = "system"  # you | agent | device | sync | system
    actor: str | None = None  # a username, a token's label, a device's label
    source: str | None = None  # the source whose data it is ("microsoft_365"), for syncs and imports
    sync_run_id: str | None = None
    action: str | None = None  # overrides what the store would call it (created, updated, …)
    note: str | None = None


_current: ContextVar[Change | None] = ContextVar("weaver_change", default=None)


def current_change() -> Change:
    return _current.get() or Change()


def begin_request() -> Token:
    """Start a request's change; `identify` fills it in once the caller is known."""
    return _current.set(Change())


def end_request(token: Token) -> None:
    _current.reset(token)


def identify(origin: str, actor: str | None) -> None:
    change = _current.get()
    if change is not None:
        change.origin, change.actor = origin, actor


@contextmanager
def changing(**fields: Any) -> Iterator[Change]:
    """Contact writes inside this block carry these fields, on top of what already applies."""
    change = replace(current_change(), **fields)
    token = _current.set(change)
    try:
        yield change
    finally:
        _current.reset(token)
