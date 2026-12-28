from __future__ import annotations

from datetime import UTC, datetime

from app.schemas.contact import (
    Contact,
    Photo,
    Provenance,
)
from app.services.media import MediaService
from tests.helpers import make_png_base64


def test_media_pipeline_creates_exchange_safe_artifact():
    encoded, size_bytes = make_png_base64()
    provenance = Provenance(source="apple_icloud", source_record_id="photo-1", source_field="PHOTO", imported_at=datetime.now(UTC))
    contact = Contact(display_name="Photo Person", created_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    contact.photos.append(Photo(value=encoded, size_bytes=size_bytes, provenance=provenance))
    photo = MediaService().make_exchange_safe(contact.photos[0])
    assert photo.artifacts
    artifact = photo.artifacts[0]
    assert artifact.kind == "exchange_safe"
    assert artifact.size_bytes < size_bytes
    assert artifact.width <= 240
    assert artifact.height <= 240
