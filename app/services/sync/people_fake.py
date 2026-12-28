"""FakeGooglePeople: an in-memory Google account speaking the People API, as an httpx transport.

For tests and local development (WEAVER_GOOGLE_TRANSPORT=fake). Modelled on the documented API:
`people/me/connections` with paging, `requestSyncToken` / `syncToken` (deleted people carry
`metadata.deleted`), a token that expires (400 FAILED_PRECONDITION), `createContact`,
`updateContact` with `updatePersonFields` and an etag check, `deleteContact`,
`updateContactPhoto`, contact groups, and photo URLs. New contacts join `myContacts`. It is a test
double written from the documentation, not a recording.

- `google_create` / `google_edit` / `google_delete` act as the user in Google Contacts.
- `stale_reads`: the next N connection listings answer from before the latest writes (Google's
  sync index lags behind mutations).
- `throttle(n)`: the next n requests answer 429.
"""

from __future__ import annotations

import base64
import copy
import json
from itertools import count
from typing import Any
from urllib.parse import parse_qs

import httpx

PHOTO_HOST = "lh3.googleusercontent.com"


class FakeGooglePeople:
    def __init__(self, people: list[dict] | None = None, *, page_size: int = 100) -> None:
        self.page_size = page_size
        self.people: dict[str, dict] = {}
        self.changed: dict[str, int] = {}
        self.deleted: dict[str, int] = {}
        self.photos: dict[str, bytes] = {}
        self.groups: dict[str, dict] = {
            "contactGroups/myContacts": {"resourceName": "contactGroups/myContacts", "name": "myContacts", "groupType": "SYSTEM_CONTACT_GROUP"},
            **{f"contactGroups/{g}": {"resourceName": f"contactGroups/{g}", "name": g, "groupType": "SYSTEM_CONTACT_GROUP"} for g in ("starred", "friends", "family", "coworkers")},
        }
        self.requests: list[tuple[str, str]] = []
        self._seq = count(1)
        self._ids = count(1)
        self.now = 0
        self.token_floor = 0
        self.stale_reads = 0
        self._snapshot: tuple[dict, dict, dict] | None = None
        self._throttle = 0
        for person in people or []:
            self.google_create(person)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ------------------------------------------------------------------ the user, in Google Contacts

    def google_create(self, person: dict) -> dict:
        resource = f"people/c{next(self._ids)}"
        body = {**copy.deepcopy(person), "resourceName": resource}
        body.setdefault("memberships", [{"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}}])
        self._touch(resource, body)
        return self.people[resource]

    def google_edit(self, resource: str, **fields: Any) -> dict:
        self._touch(resource, {**self.people[resource], **fields})
        return self.people[resource]

    def google_delete(self, resource: str) -> None:
        self._remember()
        self.now = next(self._seq)
        self.people.pop(resource)
        self.changed.pop(resource, None)
        self.deleted[resource] = self.now

    def find(self, given: str) -> list[dict]:
        return [p for p in self.people.values() if any(n.get("givenName") == given for n in p.get("names") or [])]

    def expire_tokens(self) -> None:
        self.token_floor = self.now

    def throttle(self, n: int) -> None:
        self._throttle = n

    def _touch(self, resource: str, body: dict) -> None:
        self._remember()
        self.now = next(self._seq)
        body["etag"] = f"%Eg{self.now:04d}{resource[-3:]}"
        self.people[resource] = body
        self.changed[resource] = self.now
        self.deleted.pop(resource, None)

    def _remember(self) -> None:
        self._snapshot = (copy.deepcopy(self.people), dict(self.changed), dict(self.deleted))

    # ------------------------------------------------------------------ HTTP

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if self._throttle:
            self._throttle -= 1
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}})
        if request.url.host == PHOTO_HOST:
            data = self.photos.get(path.lstrip("/"))
            return httpx.Response(200, content=data, headers={"Content-Type": "image/jpeg"}) if data else httpx.Response(404)
        if request.headers.get("authorization", "").split(" ")[-1] in ("", "expired"):
            return httpx.Response(401, json={"error": {"code": 401, "status": "UNAUTHENTICATED", "message": "Request had invalid authentication credentials."}})
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        body = json.loads(request.content) if request.content else {}
        path = path.removeprefix("/v1/")
        if request.method == "GET" and path == "people/me/connections":
            return self._connections(params)
        if request.method == "GET" and path == "contactGroups":
            return httpx.Response(200, json={"contactGroups": list(self.groups.values()), "totalItems": len(self.groups)})
        if request.method == "POST" and path == "contactGroups":
            name = body["contactGroup"]["name"]
            resource = f"contactGroups/g{next(self._ids)}"
            self.groups[resource] = {"resourceName": resource, "name": name, "groupType": "USER_CONTACT_GROUP"}
            return httpx.Response(200, json=self.groups[resource])
        if request.method == "POST" and path == "people:createContact":
            body.pop("etag", None)
            return httpx.Response(200, json=self._out(self.google_create(body)))
        resource, _, verb = path.partition(":")
        if resource not in self.people:
            return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND", "message": "Requested entity was not found."}})
        if request.method == "GET" and not verb:
            return httpx.Response(200, json=self._out(self.people[resource]))
        if request.method == "PATCH" and verb == "updateContact":
            current = self.people[resource]
            if body.get("etag") != current["etag"]:
                return httpx.Response(400, json={"error": {"code": 400, "status": "FAILED_PRECONDITION", "message": "Request person.etag is different than the current person.etag. Clear local cache and get the latest person."}})
            updated = dict(current)
            for field in params.get("updatePersonFields", "").split(","):
                if field:
                    updated[field] = body.get(field) or []
            self._touch(resource, updated)
            return httpx.Response(200, json=self._out(self.people[resource]))
        if request.method == "PATCH" and verb == "updateContactPhoto":
            key = f"photo/{resource.split('/')[-1]}-{self.now + 1}"
            self.photos[key] = base64.b64decode(body["photoBytes"])
            self._touch(resource, {**self.people[resource], "photos": [{"url": f"https://{PHOTO_HOST}/{key}", "metadata": {"primary": True}}]})
            return httpx.Response(200, json={"person": self._out(self.people[resource])})
        if request.method == "DELETE" and verb == "deleteContact":
            self.google_delete(resource)
            return httpx.Response(200, json={})
        return httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": f"unsupported {request.method} {path}"}})

    def set_photo(self, resource: str, data: bytes) -> None:
        """The user sets a photo in Google Contacts."""
        key = f"photo/{resource.split('/')[-1]}-u{self.now + 1}"
        self.photos[key] = data
        self.google_edit(resource, photos=[{"url": f"https://{PHOTO_HOST}/{key}", "metadata": {"primary": True}}])

    def _connections(self, params: dict) -> httpx.Response:
        token = params.get("syncToken")
        since = 0
        if token:
            since = int(token.removeprefix("sync-")) if token.startswith("sync-") else -1
            if since < 0 or since <= self.token_floor or since > self.now:
                return httpx.Response(400, json={"error": {"code": 400, "status": "FAILED_PRECONDITION", "message": "Sync token is expired. Clear local cache and retry call without the sync token."}})
        people, changed, deleted = self.people, self.changed, self.deleted
        if self.stale_reads and self._snapshot is not None:
            self.stale_reads -= 1
            people, changed, deleted = self._snapshot
        entries = sorted([(changed[r], r, False) for r in people if changed[r] > since] + ([(seq, r, True) for r, seq in deleted.items() if seq > since] if since else []))
        start = int(params.get("pageToken") or 0)
        page = entries[start : start + self.page_size]
        out: dict[str, Any] = {"connections": [{"resourceName": r, "etag": f"%deleted{seq}", "metadata": {"deleted": True}} if gone else self._out(people[r]) for seq, r, gone in page]}
        if start + self.page_size < len(entries):
            out["nextPageToken"] = str(start + self.page_size)
        else:
            out["nextSyncToken"] = f"sync-{self.now}"
        return httpx.Response(200, json=out)

    @staticmethod
    def _out(person: dict) -> dict:
        """As Google answers: with output-only metadata and formatted types added."""
        out = copy.deepcopy(person)
        for field in ("emailAddresses", "phoneNumbers", "addresses", "urls"):
            for item in out.get(field) or []:
                if item.get("type"):
                    item["formattedType"] = item["type"].title()
                item["metadata"] = {"primary": item is out[field][0], "source": {"type": "CONTACT"}}
        if out.get("names"):
            name = out["names"][0]
            name["displayName"] = name.get("unstructuredName") or " ".join(p for p in (name.get("givenName"), name.get("familyName")) if p)
        out["metadata"] = {"sources": [{"type": "CONTACT", "etag": out.get("etag")}]}
        return out
