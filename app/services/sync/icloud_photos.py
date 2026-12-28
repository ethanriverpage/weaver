"""iCloud contact photos: fetched with the account's own credentials, once.

iCloud's CardDAV cards don't carry the image. They carry `PHOTO;VALUE=uri:https://gateway.icloud.com/…`,
which answers 401 without the Apple ID and app-specific password. The importer keeps such a URI
and never fetches it (an arbitrary vCard's URL could point anywhere). The iCloud sync is the one
place that knows the URL belongs to the account it's signed in to, so it fetches it here:

- only `https://…icloud.com/…` URLs, through the job's authenticated CardDAV client;
- each URL once: a photo already stored with its bytes is reused, by URL;
- image/* only, at most 10 MB; a failure leaves the photo as a reference and is retried next run.

The photo keeps its `uri`, so a card Weaver writes back to iCloud names iCloud's own photo instead of
re-uploading it (which iCloud would turn into a new URL, and that into a change on every run).
"""

from __future__ import annotations

import base64
import logging
import re
from typing import TYPE_CHECKING

from app.core.storage import ContactStore
from app.schemas.contact import Contact, Photo
from app.services.media import MediaService

if TYPE_CHECKING:
    from app.services.sync.carddav_client import CardDAVClient

logger = logging.getLogger("weaver")

ICLOUD_PHOTO = re.compile(r"^https://([a-z0-9-]+\.)*icloud\.com/", re.IGNORECASE)
MAX_PHOTO_BYTES = 10 * 1024 * 1024


def is_icloud_photo(uri: str | None) -> bool:
    return bool(uri and ICLOUD_PHOTO.match(uri))


def unfetched(photo: Photo) -> bool:
    return not photo.value and is_icloud_photo(photo.uri)


class ICloudPhotos:
    def __init__(self, store: ContactStore, media: MediaService, client: CardDAVClient | None) -> None:
        self.store = store
        self.media = media
        self.client = client  # None: reuse stored photos only (a preview never calls iCloud)
        self._known: dict[str, Photo] | None = None
        self._failed: set[str] = set()
        self.fetched = 0

    def known(self) -> dict[str, Photo]:
        if self._known is None:
            self._known = {p.uri: p for _, p in self.store.list_photos() if p.uri and p.value}
        return self._known

    def lookup(self, uri: str) -> Photo | None:
        found = self.known().get(uri)
        if found is None and self.client is not None and uri not in self._failed:
            found = self._fetch(uri)
        return found

    def _fetch(self, uri: str) -> Photo | None:
        assert self.client is not None
        try:
            response = self.client.request("GET", uri)
        except Exception as exc:  # network, auth: try again next run
            logger.warning("icloud_photo_fetch_failed error=%s", type(exc).__name__)
            self._failed.add(uri)
            return None
        mime = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if response.status_code != 200 or not mime.startswith("image/") or len(response.content) > MAX_PHOTO_BYTES:
            logger.warning("icloud_photo_fetch_refused status=%s type=%s bytes=%s", response.status_code, mime or "-", len(response.content))
            self._failed.add(uri)
            return None
        photo = Photo(value=base64.b64encode(response.content).decode(), size_bytes=len(response.content), mime_type=mime, uri=uri)
        try:
            photo = self.media.make_exchange_safe(photo)
        except Exception:  # not an image Pillow reads: keep the bytes
            pass
        self.known()[uri] = photo
        self.fetched += 1
        return photo

    def hydrate(self, contact: Contact) -> bool:
        """Fill in the bytes of the contact's iCloud photo references. True if any changed."""
        changed = False
        for index, photo in enumerate(contact.photos):
            if unfetched(photo) and (got := self.lookup(photo.uri or "")) is not None:
                contact.photos[index] = photo.model_copy(update={"value": got.value, "size_bytes": got.size_bytes, "mime_type": got.mime_type, "width": got.width, "height": got.height, "artifacts": got.artifacts})
                changed = True
        return changed

    def backfill(self, limit: int = 500) -> int:
        """Contacts imported before photos were fetched: fill them in (a re-import wouldn't, as the
        card itself is unchanged). Each changed contact fans out, so Outlook gets the photo."""
        done = 0
        for contact_id in self.store.contact_ids_with_photo_refs()[:limit]:
            contact = self.store.get(contact_id)
            if contact is not None and contact.retention_state == "active" and self.hydrate(contact):
                self.store.upsert(contact)
                done += 1
        return done


def without_icloud_bytes(contact: Contact) -> Contact:
    """The contact as written back to iCloud: an iCloud photo is named by its URL, not re-uploaded."""
    if not any(p.value and is_icloud_photo(p.uri) for p in contact.photos):
        return contact
    return contact.model_copy(update={"photos": [p.model_copy(update={"value": ""}) if p.value and is_icloud_photo(p.uri) else p for p in contact.photos]})
