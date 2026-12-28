"""iCloud photos are URLs behind the account's login: the sync fetches them once and keeps the URL."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.services.exporters.vcard import VCardExporter
from tests.fake_icloud import PHOTO_HOST, FakeICloud
from tests.test_icloud_two_way import card, run, setup

PATH = "/contacts/1234567/photo/ada.jpg"
URL = f"https://{PHOTO_HOST}{PATH}"


def jpeg(color=(200, 30, 30), size=(400, 400)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="JPEG")
    return out.getvalue()


def photo_card(url: str = URL) -> str:
    return card("uid-ada", "Ada Lovelace", email="ada@example.com", extra=f"PHOTO;VALUE=uri;X-ABCROP-RECTANGLE=ABClipRect_1&0&0&400&400&x:{url}")


def photo_gets(fake: FakeICloud) -> list:
    return [r for r in fake.requests if r[1] == PHOTO_HOST]


@pytest.fixture
def fake():
    icloud = FakeICloud()
    icloud.photos[PATH] = jpeg()
    icloud.put("uid-ada", photo_card())
    return icloud


def ada(store):
    [contact] = [c for c in store.list() if c.display_name == "Ada Lovelace"]
    return contact


def test_the_photo_is_fetched_once_with_the_account_and_made_exchange_safe(app, services, store, fake):
    job = setup(app, services, fake)
    run(services, job)
    [photo] = ada(store).photos
    assert photo.value and photo.uri == URL and photo.mime_type == "image/jpeg" and photo.size_bytes == len(fake.photos[PATH])
    assert [a.kind for a in photo.artifacts] == ["exchange_safe"]
    assert len(photo_gets(fake)) == 1

    run(services, job)
    run(services, job)
    assert len(photo_gets(fake)) == 1  # reused by URL, never fetched again
    assert fake.writes == []  # and nothing is written back: iCloud's own photo URL is kept


def test_cards_written_back_name_icloud_photos_and_devices_get_the_image(app, services, store, fake):
    job = setup(app, services, fake)
    run(services, job)
    contact = ada(store)
    to_icloud = services.icloud_sync.desired(contact)
    assert URL in to_icloud and "ENCODING=b" not in to_icloud
    to_device = VCardExporter("apple").serialize(contact)  # what Weaver's own CardDAV serves an iPhone
    assert "ENCODING=b" in to_device and URL not in to_device


def test_photos_imported_before_this_are_filled_in(app, services, store, fake):
    image = fake.photos.pop(PATH)  # the first run can't get it
    job = setup(app, services, fake)
    run(services, job)
    [photo] = ada(store).photos
    assert not photo.value and photo.uri == URL
    seq = ada(store).sync_seq

    fake.photos[PATH] = image  # the card itself hasn't changed, so only the backfill can fill it in
    runs = run(services, job)
    assert ada(store).photos[0].value and ada(store).sync_seq > seq
    assert runs["import"][0].config["photos_fetched"] == 1
    assert fake.writes == []


def test_only_icloud_urls_are_fetched(app, services, store):
    fake = FakeICloud()
    fake.put("uid-ada", photo_card("https://photos.example.com/ada.jpg"))
    job = setup(app, services, fake)
    run(services, job)
    [photo] = ada(store).photos
    assert not photo.value and photo.uri == "https://photos.example.com/ada.jpg"
    assert [r for r in fake.requests if r[1] not in ("contacts.icloud.com", "p42-contacts.icloud.com")] == []
