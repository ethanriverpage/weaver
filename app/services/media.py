from __future__ import annotations

import base64
import io
from datetime import UTC, datetime

from PIL import Image

from app.schemas.contact import Contact, MediaArtifact, Photo, Provenance

# Formats every browser shows. An iPhone's HEIC original isn't one, but its thumbnail is a JPEG.
BROWSER_IMAGES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def browser_photo(contact: Contact) -> tuple[bytes, str] | None:
    """The contact's photo as (bytes, type): its small thumbnail when there is one."""
    for photo in contact.photos:
        for image in (*(a for a in photo.artifacts if a.kind == "exchange_safe"), photo):
            if image.value and image.mime_type in BROWSER_IMAGES:
                return base64.b64decode(image.value), image.mime_type
    return None


class MediaService:
    def make_exchange_safe(self, photo: Photo | dict, provenance: Provenance | None = None, max_dimension: int = 240, max_bytes: int = 10240) -> Photo:
        photo = Photo.model_validate(photo)
        raw = base64.b64decode(photo.value)
        image = Image.open(io.BytesIO(raw))
        original_width, original_height = image.size
        image.thumbnail((max_dimension, max_dimension))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=72, optimize=True)
        derived = buffer.getvalue()
        quality = 65
        while len(derived) > max_bytes and quality >= 30:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=quality, optimize=True)
            derived = buffer.getvalue()
            quality -= 5
        encoded = base64.b64encode(derived).decode()
        artifact = MediaArtifact(kind="exchange_safe", mime_type="image/jpeg", value=encoded, size_bytes=len(derived), width=image.size[0], height=image.size[1], created_at=datetime.now(UTC), metadata={"original_size_bytes": photo.size_bytes, "original_width": original_width, "original_height": original_height, "max_bytes": max_bytes}, provenance=provenance or photo.provenance)
        # Trust the bytes over the declared TYPE parameter.
        photo.mime_type = Image.MIME.get(image.format or "", None) or photo.mime_type or "image/jpeg"
        photo.width = original_width
        photo.height = original_height
        photo.artifacts = [item for item in photo.artifacts if item.kind != "exchange_safe"] + [artifact]
        return photo
