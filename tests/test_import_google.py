from __future__ import annotations

from tests.helpers import FIXTURES, import_google


def test_google_csv_import_maps_labels_phonetics_and_raw_fields(services, store):
    payload = "Name,Given Name,Additional Name,Family Name,Given Name Yomi,Family Name Yomi,E-mail 1 - Type,E-mail 1 - Value,Phone 1 - Type,Phone 1 - Value,Organization 1 - Name,Organization 1 - Title,Profile URL,Notes\nEthan Page,Ethan,River,Page,Ee-than,Peij,Work,ethan@example.com,Mobile,+1-555-1212,PageTek,Founder,https://example.com/ethan,hello\n"
    contacts = import_google(services, payload)
    contact = contacts[0]
    assert contact.name.phonetic_first == "Ee-than"
    assert contact.name.phonetic_last == "Peij"
    assert contact.emails[0].label == "Work"
    assert contact.urls[0].value == "https://example.com/ethan"
    assert any(field.name == "PROFILE_URL" for field in contact.raw_fields)


def test_google_csv_fixture_imports_one_contact_per_row(services, store):
    contacts = import_google(services, (FIXTURES / "google" / "legacy-export.csv").read_text())

    assert [contact.display_name for contact in contacts] == ["Avery Quinn Halloway", "Rowan Ellis"]
    avery = contacts[0]
    assert avery.name.middle == "Quinn"
    assert avery.organization.company == "Lantern & Finch Cartography"
    assert avery.emails[0].value == "avery@lanternfinch.example"
    assert any(field.name == "GROUP_MEMBERSHIP" for field in avery.raw_fields)


# ---------------------------------------------------------------------- full mapping


def test_legacy_fixture_maps_every_slot(services):
    avery, rowan = import_google(services, (FIXTURES / "google" / "legacy-export.csv").read_text())

    assert [(e.label, e.value, e.is_primary) for e in avery.emails] == [
        ("Work", "avery@lanternfinch.example", True),
        ("Home", "avery.halloway@mail.example", False),
        ("Old School", "aves@inbox.example", False),
        ("Alumni", "a.halloway@alumni.example", False),
    ]
    assert [(p.label, p.value) for p in avery.phones] == [("Mobile", "+1 404-555-0142"), ("London Desk", "+44 20 7946 0018")]
    [address] = avery.addresses
    assert (address.label, address.street, address.city, address.region, address.postal_code, address.country) == ("Home", "12 Juniper Row\nApt 3", "Decatur", "GA", "30030", "United States")
    [birthday] = avery.events
    assert (birthday.kind, birthday.value, birthday.omit_year) == ("birthday", "--11-02", True)
    assert avery.nickname == "Aves"
    assert avery.organization.department == "Survey Division"
    assert [(i.service, i.value, i.label) for i in avery.im_handles] == [("Skype", "avery.halloway.example", None)]
    assert [(r.label, r.value) for r in avery.relationships] == [("Spouse", "Morgan Halloway")]
    assert [(u.label, u.value) for u in avery.urls] == [("Profile", "https://lanternfinch.example/avery")]
    assert avery.tags == ["Starred", "Cartographers"]  # `* myContacts` is on every contact, so it isn't a tag
    assert rowan.tags == []
    assert avery.emails[0].provenance.label_field == "E-mail 1 - Type"


def test_current_export_headers_are_mapped(services):
    avery, harbor = import_google(services, (FIXTURES / "google" / "contacts-export.csv").read_text(), label="contacts.csv")

    assert (avery.name.prefix, avery.name.first, avery.name.middle, avery.name.last, avery.name.suffix) == ("Dr.", "Avery", "Quinn", "Halloway", "PhD")
    assert (avery.name.phonetic_first, avery.name.phonetic_middle, avery.name.phonetic_last) == ("AY-vuh-ree", "KWIN", "HAL-oh-way")
    assert avery.display_name == "Dr. Avery Quinn Halloway PhD"
    assert avery.field_provenance["name.first"].source_field == "First Name"
    assert (avery.organization.company, avery.organization.title, avery.organization.department) == ("Lantern & Finch Cartography", "Principal Cartographer", "Survey Division")
    assert len(avery.phones) == 5 and avery.phones[4].label == "Work Fax"
    assert [e.value for e in avery.emails] == ["avery@lanternfinch.example", "avery.halloway@mail.example", "aves@inbox.example"]  # ` ::: ` splits a cell
    assert avery.emails[2].label == "Home"
    home, studio = avery.addresses
    assert (home.street, home.extended) == ("12 Juniper Row", "Apt 3")
    assert studio.label == "Studio" and studio.street == "4 Wharf Lane\nLondon E1W 1AA\nUnited Kingdom" and studio.city is None
    assert [(e.kind, e.label, e.value) for e in avery.events] == [("birthday", None, "--11-02"), ("anniversary", "Anniversary", "2014-06-21"), ("custom", "First Survey", "2012-04-09")]
    assert [(r.label, r.value) for r in avery.relationships] == [("Spouse", "Morgan Halloway"), ("Field Partner", "Rowan Ellis")]
    [photo] = avery.photos
    assert (photo.uri, photo.value) == ("https://photos.example/avery.jpg", "")
    assert avery.tags == ["Starred", "Cartographers", "Field Team"]
    assert any(f.name == "CUSTOM_FIELD_1_-_VALUE" for f in avery.raw_fields)
    assert avery.source_records[0].metadata["file_as"] == "Halloway, Avery"

    assert harbor.display_name == "Harbor Lights Survey Co."  # no name columns: falls back to the organization
    assert harbor.tags == []


def test_google_reimport_is_idempotent(services):
    text = (FIXTURES / "google" / "contacts-export.csv").read_text()
    import_google(services, text)
    report = services.google_importer.import_text(text)
    assert (report.unchanged, report.created, report.updated) == (2, 0, 0)


def test_display_name_falls_back_to_email(services):
    [contact] = import_google(services, "E-mail 1 - Label,E-mail 1 - Value\nWork,only@example.com\n")
    assert contact.display_name == "only@example.com"
