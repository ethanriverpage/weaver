"""An in-memory Microsoft Graph mailbox, served as an httpx transport.

Used by the tests and by `WEAVER_GRAPH_TRANSPORT=fake` for local development. It implements the
slice of Graph that Weaver uses, with Graph's behaviour where it matters for sync:

- `contacts/delta` with `@odata.nextLink` paging, an `@odata.deltaLink`, `@removed` entries,
  and 410 once a delta token is expired (`expire_delta_tokens()`).
- Every write gets a new `changeKey` and `@odata.etag`; `PATCH` / `DELETE` honour `If-Match`
  with 412.
- `contacts/delta` cuts `personalNotes` off at 255 characters; reading one contact gives all of it.
- `photo/$value` GET / PUT (a PUT changes the contact's changeKey, as in Exchange).
- `throttle(n)`: the next n requests answer 429 with `Retry-After`.

`outlook_*` methods change the mailbox the way a person in Outlook would.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime
from itertools import count
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

_CONTACT = re.compile(r"^/v1\.0/me/contacts/([^/]+)$")
_PHOTO = re.compile(r"^/v1\.0/me/contacts/([^/]+)/photo/\$value$")
_FOLDER = re.compile(r"^/v1\.0/me(?:/contactFolders/([^/]+))?/contacts(/delta)?$")
DEFAULT_FOLDER = "default-folder"


class FakeGraph:
    def __init__(self, contacts: list[dict] | None = None, *, page_size: int = 50) -> None:
        self.page_size = page_size
        self.contacts: dict[str, dict] = {}
        self.extended: dict[str, list[dict]] = {}
        self.photos: dict[str, bytes] = {}
        self.changed_at: dict[str, int] = {}  # id -> sequence of its last change (create, edit, delete)
        self.deleted: set[str] = set()
        self.requests: list[tuple[str, str]] = []
        self.events: list[dict] = []  # calendar events: served by calendarView, filtered by start
        self._seq = count(1)
        self._ids = count(1)
        self._prefix = uuid4().hex[:8]  # Graph ids are unique across mailboxes, so two fakes mustn't collide
        self.now = 0
        self.token_floor = 0
        self._throttle = 0
        for contact in contacts or []:
            self.outlook_create(contact)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ------------------------------------------------------------------ Outlook-side changes

    def outlook_create(self, payload: dict, *, folder: str = DEFAULT_FOLDER) -> dict:
        contact_id = payload.get("id") or f"AAMk-fake-{self._prefix}-{next(self._ids)}"
        body = {k: v for k, v in payload.items() if k not in ("id", "changeKey", "@odata.etag", "singleValueExtendedProperties")}
        self.contacts[contact_id] = {**body, "id": contact_id, "parentFolderId": folder}
        self._touch(contact_id)
        return self.get(contact_id)

    def outlook_edit(self, contact_id: str, **fields: Any) -> dict:
        self.contacts[contact_id].update(fields)
        self._touch(contact_id)
        return self.get(contact_id)

    def exchange_restamp(self, contact_id: str) -> None:
        """Exchange bumping a contact's changeKey on its own, with nothing in it changed."""
        self._touch(contact_id)

    def outlook_delete(self, contact_id: str) -> None:
        self._delete(contact_id)

    def outlook_set_photo(self, contact_id: str, data: bytes) -> None:
        self.photos[contact_id] = data
        self._touch(contact_id)

    def throttle(self, times: int) -> None:
        self._throttle = times

    def expire_delta_tokens(self) -> None:
        self.token_floor = self.now

    def get(self, contact_id: str) -> dict:
        return copy.deepcopy(self.contacts[contact_id])

    def find(self, **fields: Any) -> list[dict]:
        return [self.get(i) for i, c in self.contacts.items() if all(c.get(k) == v for k, v in fields.items())]

    # ------------------------------------------------------------------ the HTTP side

    def _calendar_view(self, request: httpx.Request) -> httpx.Response:
        """`/me/calendarView` (or a calendar's): events starting in [startDateTime, endDateTime),
        two per page so paging is exercised."""
        start, end = request.url.params["startDateTime"][:19], request.url.params["endDateTime"][:19]
        found = sorted((e for e in self.events if start <= e["start"]["dateTime"][:19] < end), key=lambda e: e["start"]["dateTime"])
        offset = int(request.url.params.get("$skip", "0"))
        page = {"value": found[offset : offset + 2]}
        if offset + 2 < len(found):
            page["@odata.nextLink"] = str(request.url.copy_merge_params({"$skip": str(offset + 2)}))
        return httpx.Response(200, json=page)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if self._throttle > 0:
            self._throttle -= 1
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": {"code": "TooManyRequests", "message": "Slow down"}})
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return _error(401, "InvalidAuthenticationToken", "Access token is empty.")
        if path.endswith("/calendarView"):
            return self._calendar_view(request)
        if match := _PHOTO.match(path):
            return self._photo(request, match[1])
        if match := _FOLDER.match(path):
            folder = match[1] or DEFAULT_FOLDER
            if match[2]:
                return self._delta(request, folder)
            if request.method == "POST":
                body = json.loads(request.content)
                created = self.outlook_create(body, folder=folder)
                self.extended[created["id"]] = body.get("singleValueExtendedProperties") or []
                return httpx.Response(201, json=created)
        if match := _CONTACT.match(path):
            contact_id = match[1]
            if contact_id not in self.contacts:
                return _error(404, "ErrorItemNotFound", "The specified object was not found in the store.")
            if request.method == "GET":
                return httpx.Response(200, json=self.get(contact_id))
            if_match = request.headers.get("if-match")
            if if_match and if_match != self.contacts[contact_id]["@odata.etag"]:
                return _error(412, "ErrorIrresolvableConflict", "The change key passed in the request does not match the current change key for the item.")
            if request.method == "PATCH":
                body = json.loads(request.content)
                if "singleValueExtendedProperties" in body:
                    self.extended[contact_id] = body.pop("singleValueExtendedProperties") or []
                return httpx.Response(200, json=self.outlook_edit(contact_id, **body))
            if request.method == "DELETE":
                self._delete(contact_id)
                return httpx.Response(204)
        return _error(400, "BadRequest", f"FakeGraph doesn't implement {request.method} {path}")

    def _delta(self, request: httpx.Request, folder: str) -> httpx.Response:
        query = {k: v[0] for k, v in parse_qs(urlsplit(str(request.url)).query).items()}
        if "$skiptoken" in query:
            since, offset, upto = (int(x) for x in query["$skiptoken"].split("."))
        else:
            since = int(query.get("$deltatoken", "0"))
            if since and since <= self.token_floor:
                return _error(410, "syncStateNotFound", "The sync state generation is not found.")
            offset, upto = 0, self.now
        changed = sorted((seq, i) for i, seq in self.changed_at.items() if since < seq <= upto and (i in self.deleted or self.contacts.get(i, {}).get("parentFolderId") == folder))
        if not since:  # a full sync lists what exists, not past deletions
            changed = [(seq, i) for seq, i in changed if i not in self.deleted]
        page = changed[offset : offset + self.page_size]
        value = [{"id": i, "@removed": {"reason": "deleted"}} if i in self.deleted else self._in_delta(i) for _, i in page]
        base = f"{request.url.scheme}://{request.url.host}{request.url.path}"
        body: dict[str, Any] = {"value": value}
        if offset + self.page_size < len(changed):
            body["@odata.nextLink"] = f"{base}?$skiptoken={since}.{offset + self.page_size}.{upto}"
        else:
            body["@odata.deltaLink"] = f"{base}?$deltatoken={upto}"
        return httpx.Response(200, json=body)

    def _in_delta(self, contact_id: str) -> dict:
        contact = self.get(contact_id)
        if contact.get("personalNotes"):
            contact["personalNotes"] = contact["personalNotes"][:255]
        return contact

    def _photo(self, request: httpx.Request, contact_id: str) -> httpx.Response:
        if contact_id not in self.contacts:
            return _error(404, "ErrorItemNotFound", "The specified object was not found in the store.")
        if request.method == "PUT":
            self.outlook_set_photo(contact_id, request.content)
            return httpx.Response(200)
        if contact_id not in self.photos:
            return _error(404, "ImageNotFound", "The photo wasn't found.")
        return httpx.Response(200, content=self.photos[contact_id], headers={"Content-Type": "image/jpeg"})

    def _touch(self, contact_id: str) -> None:
        self.now = next(self._seq)
        self.changed_at[contact_id] = self.now
        self.deleted.discard(contact_id)
        change_key = f"ck{self.now}"
        self.contacts[contact_id].update({"changeKey": change_key, "@odata.etag": f'W/"{change_key}"', "lastModifiedDateTime": datetime.now(UTC).isoformat()})

    def _delete(self, contact_id: str) -> None:
        self.contacts.pop(contact_id, None)
        self.photos.pop(contact_id, None)
        self.now = next(self._seq)
        self.changed_at[contact_id] = self.now
        self.deleted.add(contact_id)


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})
