"""A small Google People API client on httpx.

- `connections()` lists `people/me/connections` with `requestSyncToken`, following `nextPageToken`;
  with a sync token it returns only changes, deleted people marked `metadata.deleted`. Google
  forgets a token after about 7 days idle (400 FAILED_PRECONDITION "expired sync token", or 410),
  which raises `SyncTokenExpired` so the caller does a full resync.
- Writes go one at a time (Google's quota is per user per minute) and retry 429 / 503 with
  `Retry-After` or exponential backoff. An etag mismatch on `updateContact` raises `EtagMismatch`.
- `settle()`: Google's sync index lags behind writes, so a read right after a write waits out a
  short gap (`mutate_gap` seconds) first.
- Logs method, path and status, never bodies or query strings (the sync token lives there).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.services.sync.graph import _retry_after

logger = logging.getLogger("weaver.google")

PEOPLE = "https://people.googleapis.com/v1"
PERSON_FIELDS = "names,nicknames,emailAddresses,phoneNumbers,addresses,organizations,birthdays,events,relations,urls,imClients,userDefined,biographies,genders,memberships,photos,metadata"
RETRY = {429, 500, 503}


class PeopleError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Google People {status}: {message}")
        self.status = status


class SyncTokenExpired(PeopleError):
    pass


class EtagMismatch(PeopleError):
    pass


class NotFound(PeopleError):
    pass


class PeopleClient:
    def __init__(self, token: Callable[[bool], str], *, transport: httpx.BaseTransport | None = None, base: str = PEOPLE, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic, max_retries: int = 5, mutate_gap: float = 2.0) -> None:
        self._token = token
        self._http = httpx.Client(transport=transport, timeout=60)
        self.base = base
        self.sleep = sleep
        self.clock = clock
        self.max_retries = max_retries
        self.mutate_gap = mutate_gap
        self._last_write: float | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> PeopleClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------------ HTTP

    def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None) -> httpx.Response:
        url = path if path.startswith("http") else f"{self.base}/{path.lstrip('/')}"
        if method == "GET":
            self.settle()
        attempt, refreshed = 0, False
        while True:
            headers = {"Authorization": f"Bearer {self._token(refreshed)}"}
            response = self._http.request(method, url, params=params, json=json, headers=headers)
            logger.info("people %s %s -> %d", method, urlsplit(url).path, response.status_code)
            if response.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if response.status_code in RETRY and attempt < self.max_retries:
                self.sleep(min(120.0, _retry_after(response) or 2.0**attempt))
                attempt += 1
                continue
            if method != "GET" and response.status_code < 300:
                self._last_write = self.clock()
            if response.status_code >= 400:
                raise _error(response)
            return response

    def settle(self) -> None:
        if self._last_write is not None:
            wait = self.mutate_gap - (self.clock() - self._last_write)
            if wait > 0:
                self.sleep(wait)
            self._last_write = None

    # ------------------------------------------------------------------ reads

    def connections(self, sync_token: str | None) -> tuple[list[dict], str | None]:
        """Every person (no token) or every change since `sync_token`, and the next sync token."""
        people: list[dict] = []
        params: dict[str, Any] = {"personFields": PERSON_FIELDS, "pageSize": 1000, "requestSyncToken": "true"}
        if sync_token:
            params["syncToken"] = sync_token
        while True:
            body = self.request("GET", "people/me/connections", params=params).json()
            people.extend(body.get("connections") or [])
            if not body.get("nextPageToken"):
                return people, body.get("nextSyncToken")
            params = {**params, "pageToken": body["nextPageToken"]}

    def get(self, resource_name: str) -> dict | None:
        try:
            return self.request("GET", resource_name, params={"personFields": PERSON_FIELDS}).json()
        except NotFound:
            return None

    def groups(self) -> list[dict]:
        groups, params = [], {"pageSize": 1000, "groupFields": "name,groupType"}
        while True:
            body = self.request("GET", "contactGroups", params=params).json()
            groups.extend(body.get("contactGroups") or [])
            if not body.get("nextPageToken"):
                return groups
            params = {**params, "pageToken": body["nextPageToken"]}

    def photo_bytes(self, url: str) -> bytes | None:
        try:
            response = self._http.get(url, timeout=30)
        except httpx.HTTPError:
            return None
        return response.content if response.status_code == 200 and response.content else None

    # ------------------------------------------------------------------ writes

    def create(self, person: dict) -> dict:
        return self.request("POST", "people:createContact", params={"personFields": PERSON_FIELDS}, json=person).json()

    def update(self, resource_name: str, person: dict, fields: list[str]) -> dict:
        return self.request("PATCH", f"{resource_name}:updateContact", params={"updatePersonFields": ",".join(fields), "personFields": PERSON_FIELDS}, json=person).json()

    def delete(self, resource_name: str) -> None:
        try:
            self.request("DELETE", f"{resource_name}:deleteContact")
        except NotFound:
            pass

    def update_photo(self, resource_name: str, photo_b64: str) -> dict:
        return self.request("PATCH", f"{resource_name}:updateContactPhoto", json={"photoBytes": photo_b64, "personFields": PERSON_FIELDS}).json().get("person") or {}

    def create_group(self, name: str) -> dict:
        return self.request("POST", "contactGroups", json={"contactGroup": {"name": name}}).json()


def _error(response: httpx.Response) -> PeopleError:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        error = {}
    message = error.get("message") or response.reason_phrase
    status = error.get("status") or ""
    lowered = message.lower()
    if response.status_code == 410 or (response.status_code == 400 and "sync token" in lowered and ("expired" in lowered or "invalid" in lowered)):
        return SyncTokenExpired(response.status_code, message)
    if response.status_code in (400, 412) and (status == "FAILED_PRECONDITION" or "etag" in lowered):
        return EtagMismatch(response.status_code, message)
    if response.status_code == 404:
        return NotFound(404, message)
    return PeopleError(response.status_code, message)
