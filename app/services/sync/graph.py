"""A small Microsoft Graph client on httpx.

- Follows `@odata.nextLink` pages and returns the final `@odata.deltaLink` of a delta query.
- Retries 429 / 503 / 504 honoring `Retry-After` (seconds or an HTTP date), with backoff when
  the header is missing, and retries a 401 once with a freshly refreshed token.
- Logs method, path (never the query string: delta and skip tokens live there), status and
  duration, never bodies.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("weaver.graph")

GRAPH = "https://graph.microsoft.com/v1.0"
RETRY_STATUSES = {429, 503, 504}


class GraphError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"Graph {status} {code}: {message}".rstrip(": "))
        self.status = status
        self.code = code


class PreconditionFailed(GraphError):
    """412: the item changed since the ETag Weaver sent (someone edited it in Outlook)."""


class SyncStateGone(GraphError):
    """410: the delta token expired; start again with a full sync."""


class NotFound(GraphError):
    pass


class GraphClient:
    def __init__(self, token: Callable[[bool], str], *, transport: httpx.BaseTransport | None = None, base: str = GRAPH, sleep: Callable[[float], None] = time.sleep, max_retries: int = 5, max_wait: float = 120) -> None:
        self._token = token  # token(force_refresh) -> access token
        self._http = httpx.Client(transport=transport, timeout=60)
        self.base = base
        self.sleep = sleep
        self.max_retries = max_retries
        self.max_wait = max_wait

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GraphClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request(self, method: str, url: str, *, json: Any = None, content: bytes | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        target = url if url.startswith("http") else self.base + url
        refreshed = False
        attempt = 0
        while True:
            started = time.monotonic()
            response = self._http.request(method, target, json=json, content=content, headers={"Authorization": f"Bearer {self._token(refreshed)}", **(headers or {})})
            logger.info("graph %s %s -> %d (%.0f ms)", method, urlsplit(target).path, response.status_code, (time.monotonic() - started) * 1000)
            if response.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if response.status_code in RETRY_STATUSES and attempt < self.max_retries:
                self.sleep(min(self.max_wait, _retry_after(response) or 2.0 ** attempt))
                attempt += 1
                continue
            if response.status_code >= 400:
                raise _error(response)
            return response

    def get(self, url: str) -> dict:
        return self.request("GET", url).json()

    def pages(self, url: str) -> Iterator[dict]:
        next_url: str | None = url
        while next_url:
            page = self.get(next_url)
            yield page
            next_url = page.get("@odata.nextLink")

    def delta(self, url: str) -> tuple[list[dict], str | None]:
        items: list[dict] = []
        delta_link = None
        for page in self.pages(url):
            items.extend(page.get("value") or [])
            delta_link = page.get("@odata.deltaLink") or delta_link
        return items, delta_link

    def get_bytes(self, url: str) -> bytes | None:
        try:
            return self.request("GET", url).content
        except NotFound:
            return None


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    if value.strip().isdigit():
        return float(value)
    try:
        return max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return None


def _error(response: httpx.Response) -> GraphError:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        error = {}
    code, message = error.get("code") or "", error.get("message") or ""
    cls = {412: PreconditionFailed, 410: SyncStateGone, 404: NotFound}.get(response.status_code, GraphError)
    return cls(response.status_code, code, message)
