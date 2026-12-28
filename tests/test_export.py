"""Serializers and round-trip guarantees.

For every fixture and every profile that promises it, `import → export → import` gives an equal
canonical contact (`canonical_view`). Profiles that can't hold everything (Google CSV, Graph) are
checked on what they can hold, and their documented losses are pinned down explicitly.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.schemas.contact import Contact, CustomField, LabeledValue, Note, PastOrganization, Provenance
from app.services.exporters.microsoft_graph import BLOCK_START, WEAVER_ID_PROPERTY
from app.services.exporters.vcard import VCardExporter
from app.services.importers.apple_vcard import AppleVCardImporter
from app.services.media import MediaService
from app.services.profile_fields import COMMON_GENDERS, normalize_gender
from app.services.vcard.parser import parse_cards, physical_lines, unescape
from app.services.vcard.writer import escape_text, fold
from tests.helpers import FIXTURES, api_client, canonical_view, contacts_from

FIXTURE_LOADERS = {
    "apple": lambda svc: svc.apple_importer.import_file(FIXTURES / "apple" / "avery-halloway.vcf"),
    "google-legacy": lambda svc: svc.google_importer.import_text((FIXTURES / "google" / "legacy-export.csv").read_text()),
    "google-current": lambda svc: svc.google_importer.import_text((FIXTURES / "google" / "contacts-export.csv").read_text()),
    "graph": lambda svc: svc.graph_importer.import_contacts(json.loads((FIXTURES / "microsoft" / "contacts.json").read_text())["value"]),
}


def reimport(services, target: str, contacts: list[Contact]) -> list[Contact]:
    """Export with the real target, then parse the output with the matching importer (no storage)."""
    body = services.exports.render(contacts, target)
    if target in {"apple", "vcard"}:
        return [services.apple_importer.parse_card(card).fragment for card in parse_cards(body)]
    if target == "google":
        return [services.google_importer.parse_row(row, index=i, label=None).fragment for i, row in enumerate(csv.DictReader(io.StringIO(body)))]
    return [services.graph_importer.parse_contact({"id": f"rt-{i}", **payload}).fragment for i, payload in enumerate(json.loads(body))]


def differing_fields(before: Contact, after: Contact) -> set[str]:
    a, b = canonical_view(before), canonical_view(after)
    return {key for key in a if a[key] != b[key]}


# ---------------------------------------------------------------------- round trips


@pytest.mark.parametrize("fixture", list(FIXTURE_LOADERS))
@pytest.mark.parametrize("target", ["apple", "vcard"])
def test_vcard_profiles_round_trip_every_fixture(services, fixture, target):
    contacts = contacts_from(services, FIXTURE_LOADERS[fixture](services))
    for before, after in zip(contacts, reimport(services, target, contacts), strict=True):
        assert canonical_view(after) == canonical_view(before)


@pytest.mark.parametrize("fixture", ["google-legacy", "google-current"])
def test_google_csv_round_trips_google_fixtures(services, fixture):
    contacts = contacts_from(services, FIXTURE_LOADERS[fixture](services))
    for before, after in zip(contacts, reimport(services, "google", contacts), strict=True):
        assert canonical_view(after) == canonical_view(before)


def test_graph_round_trips_the_graph_fixture(services):
    contacts = contacts_from(services, FIXTURE_LOADERS["graph"](services))
    for before, after in zip(contacts, reimport(services, "microsoft", contacts), strict=True):
        assert canonical_view(after) == canonical_view(before)


def test_google_csv_losses_are_the_documented_ones(services):
    [avery] = contacts_from(services, FIXTURE_LOADERS["apple"](services))
    [after] = reimport(services, "google", [avery])
    # No columns for: address country codes, social profiles (they become websites), alternate
    # calendars, embedded photos, addressing grammar; the display name is rebuilt from the name.
    assert differing_fields(avery, after) == {"display_name", "addresses", "urls", "events", "photos", "social_profiles", "pronouns", "addressing_grammar"}
    assert [a.country_code for a in after.addresses] == [None, None, None]
    assert {u.value for u in after.urls} >= {s.value for s in avery.social_profiles}


def test_graph_keeps_what_has_no_slot_in_the_notes_block(services):
    [avery] = contacts_from(services, FIXTURE_LOADERS["apple"](services))
    payload = services.exports.export_contact(avery, "microsoft")
    notes = payload["personalNotes"]
    assert notes.startswith("Met at the 2019 mapping symposium.")
    block = notes[notes.index(BLOCK_START):]
    for expected in ("Phone (London Desk): +44 20 7946 0018", "Address (Studio): 4 Wharf Lane, London, E1W 1AA, United Kingdom", "Related (Field Partner): Rowan Ellis", "Date (anniversary): 2014-06-21", "Profile (linkedin): https://www.linkedin.example/in/averyhalloway", "Phonetic middle name: KWIN"):
        assert expected in block
    assert payload["spouseName"] == "Morgan Halloway"
    assert payload["birthday"] == "1604-11-02T11:59:00Z"
    assert payload["singleValueExtendedProperties"] == [{"id": WEAVER_ID_PROPERTY, "value": avery.contact_id}]

    # The block is stripped on import, so it never becomes a note or grows on repeated syncs, and a
    # note edited in Outlook above it is kept.
    assert notes.count(BLOCK_START) == 1
    [after] = reimport(services, "microsoft", [avery])
    assert [n.value for n in after.notes] == [avery.notes[0].value]
    edited = services.graph_importer.parse_contact({"id": "x", "personalNotes": "Edited in Outlook.\n\n" + block}).fragment
    assert [n.value for n in edited.notes] == ["Edited in Outlook."]
    only_block = services.graph_importer.parse_contact({"id": "y", "personalNotes": block}).fragment
    assert only_block.notes == []
    parsed = services.graph_importer.parse_contact({"id": "x", **payload})
    assert parsed.record.metadata["weaver_contact_id"] == avery.contact_id


def test_apple_profile_replays_unknown_x_lines_verbatim(services):
    [avery] = contacts_from(services, FIXTURE_LOADERS["apple"](services))
    original = (FIXTURES / "apple" / "avery-halloway.vcf").read_text()
    exported = services.exports.export_contact(avery, "apple")
    [card] = parse_cards(exported)
    lines = {p.line for p in card.properties}
    assert "X-ACTIVITY-ALERT:type=call\\,snd=system:default" in lines
    assert "X-ABUID:6F1A2B3C-4D5E-4F60-8A7B-9C0D1E2F3A4B:ABPerson" in lines
    # Every X-* property of the original is still there (mapped ones regenerated, others replayed).
    x_names = lambda cards: {p.name for p in cards[0].properties if p.name.startswith("X-")}  # noqa: E731
    assert x_names(parse_cards(original)) - {"X-APPLE-OMIT-YEAR"} <= x_names([card])  # omit-year is a BDAY param now
    assert "UID:6f1a2b3c-4d5e-4f60-8a7b-9c0d1e2f3a4b" in lines  # same UID: re-importing updates the same record


def test_replayed_grouped_lines_keep_their_label_and_never_collide(services):
    text = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:g\r\nFN:Grouped\r\nitem1.EMAIL:g@example.com\r\nitem1.X-ABLabel:Old\r\nitem2.X-CUSTOM-THING:secret sauce\r\nitem2.X-ABLabel:Recipe\r\nEND:VCARD\r\n"
    [contact] = contacts_from(services, services.apple_importer.import_text(text))
    [card] = parse_cards(services.exports.export_contact(contact, "apple"))
    custom = next(p for p in card.properties if p.name == "X-CUSTOM-THING")
    assert card.group_labels()[custom.group] == "Recipe"
    email = next(p for p in card.properties if p.name == "EMAIL")
    assert card.group_labels()[email.group] == "Old" and email.group != custom.group


def test_reexporting_the_apple_fixture_is_stable(services):
    """Export → import → export gives byte-identical output (no drift across syncs)."""
    [avery] = contacts_from(services, FIXTURE_LOADERS["apple"](services))
    first = services.exports.export_contact(avery, "apple")
    [card] = parse_cards(first)
    parsed = services.apple_importer.parse_card(card)
    parsed.fragment.source_records = [parsed.record]
    assert services.exports.export_contact(parsed.fragment, "apple") == first


# ---------------------------------------------------------------------- writer core and properties

_text = st.text(st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=120).map(str.strip).filter(bool)
_note = st.text(st.characters(blacklist_categories=("Cs", "Cc"), whitelist_characters="\n"), min_size=1, max_size=300).filter(str.strip)
_label = _text.filter(lambda s: not re.match(r"^_\$!<.*>!\$_$", s))


@settings(max_examples=200, deadline=None)
@given(st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\n"), min_size=1, max_size=400))
def test_fold_never_exceeds_75_octets_and_unfolds_exactly(line):
    folded = fold(line)
    physical = physical_lines(folded)
    assert all(len(p.encode("utf-8")) <= 75 for p in physical)
    assert physical[0] + "".join(p[1:] for p in physical[1:]) == line


@settings(max_examples=200, deadline=None)
@given(st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters="\r"), max_size=200))
def test_escape_is_the_inverse_of_unescape(value):
    assert unescape(escape_text(value)) == value


@st.composite
def contacts(draw):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    prov = Provenance(source="test", source_record_id="h", source_field="x", imported_at=now)
    contact = Contact(display_name=draw(_text), nickname=draw(st.none() | _text), created_at=now, updated_at=now)
    contact.name.first, contact.name.last, contact.name.middle = draw(st.none() | _text), draw(st.none() | _text), draw(st.none() | _text)
    contact.organization.company, contact.organization.title = draw(st.none() | _text), draw(st.none() | _text)
    contact.emails = [LabeledValue(value=v, label=lbl, type="email", is_primary=i == 0, provenance=prov) for i, (v, lbl) in enumerate(draw(st.lists(st.tuples(_text, st.none() | _label), max_size=3)))]
    contact.phones = [LabeledValue(value=v, label=lbl, type="tel", provenance=prov) for v, lbl in draw(st.lists(st.tuples(_text, st.none() | _label), max_size=3))]
    contact.notes = [Note(value=v, provenance=prov) for v in draw(st.lists(_note, max_size=2))]
    contact.tags = draw(st.lists(_text, max_size=4, unique=True))
    # Profile fields
    contact.gender = draw(st.none() | st.sampled_from(COMMON_GENDERS) | _text.filter(lambda s: normalize_gender(s) == s))
    contact.deceased = draw(st.booleans())
    contact.how_we_met, contact.food_preferences = draw(st.none() | _note.map(str.strip)), draw(st.none() | _text)
    contact.custom_fields = [CustomField(key=k, value=v, provenance=prov) for k, v in draw(st.lists(st.tuples(_text, _text), max_size=3))]
    partial = st.none() | st.sampled_from(["1999", "2004-07", "2012-11-30"])
    contact.past_organizations = [PastOrganization(company=c, title=t, department=d, start=a, end=b, provenance=prov) for c, t, d, a, b in draw(st.lists(st.tuples(_text, st.none() | _text, st.none() | _text, partial, partial), max_size=2))]
    return contact


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(contacts(), st.sampled_from(["apple", "generic"]))
def test_generated_contacts_survive_both_vcard_profiles(contact, profile):
    importer = AppleVCardImporter(ingest=None, media=MediaService())  # parse_card never touches storage
    output = VCardExporter(profile).serialize(contact)
    assert all(len(line.encode("utf-8")) <= 75 for line in physical_lines(output))
    [card] = parse_cards(output)
    assert canonical_view(importer.parse_card(card).fragment) == canonical_view(contact)


def test_unicode_line_separators_stay_inside_a_value(services):
    """U+2028 and U+0085 are not line breaks in vCard (they used to split the card)."""
    text = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:sep\r\nFN:Sep\r\nNOTE:one two\x85three\r\nEND:VCARD\r\n"
    [contact] = contacts_from(services, services.apple_importer.import_text(text))
    assert contact.notes[0].value == "one two\x85three"


# ---------------------------------------------------------------------- endpoints


def test_single_export_returns_the_file_with_its_content_type(app, services):
    [avery] = contacts_from(services, FIXTURE_LOADERS["apple"](services))
    client = api_client(app)
    for target, media_type, start in (("apple", "text/vcard", "BEGIN:VCARD\r\nVERSION:3.0"), ("vcard", "text/vcard", "BEGIN:VCARD\r\nVERSION:4.0"), ("google", "text/csv", "First Name,"), ("microsoft", "application/json", "[")):
        response = client.get(f"/contacts/{avery.contact_id}/export/{target}")
        assert response.status_code == 200, target
        assert response.headers["content-type"].startswith(media_type)
        assert response.text.startswith(start)
        assert response.headers["content-disposition"].startswith("attachment; filename=")
    unknown = client.get(f"/contacts/{avery.contact_id}/export/outlook")
    assert unknown.status_code == 400 and "apple, vcard, google, microsoft" in unknown.json()["detail"]


def test_bulk_export_has_every_active_contact(app, services):
    contacts = contacts_from(services, FIXTURE_LOADERS["google-legacy"](services)) + contacts_from(services, FIXTURE_LOADERS["graph"](services))
    services.merger.merge_contacts([contacts[0].contact_id, contacts[2].contact_id])  # hides one
    client = api_client(app)
    vcf = client.get("/export/apple")
    assert vcf.headers["content-disposition"] == 'attachment; filename="weaver-contacts.vcf"'
    assert len(parse_cards(vcf.text)) == 3
    rows = list(csv.DictReader(io.StringIO(client.get("/export/google").text)))
    assert len(rows) == 3 and "E-mail 2 - Value" in rows[0]  # slot count fits the widest contact
    assert len(client.get("/export/microsoft").json()) == 3
    assert client.get("/export/pdf").status_code == 400
    assert client.get("/export/apple", headers={"Authorization": ""}).status_code == 401
