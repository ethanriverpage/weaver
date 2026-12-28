"""Idempotent ingestion: source keys, revisions, the replacement rule, matching and tombstones."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from app.schemas.contact import LabeledValue, Provenance
from tests.helpers import api_client, contacts_from, import_google, import_vcard


def card(uid: str, fn: str, *, email: str | None = None, tel: str | None = None, extra: str = "") -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//macOS 15.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{fn.split()[-1]};{fn.split()[0]};;;"]
    if email:
        lines.append(f"item1.EMAIL;type=INTERNET:{email}")
        lines.append("item1.X-ABLabel:_$!<Home>!$_")
    if tel:
        lines.append(f"TEL;type=CELL:{tel}")
    if extra:
        lines.extend(extra.strip().splitlines())
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def many_cards(n: int, *, edit: int | None = None) -> str:
    return "".join(card(f"bulk-{i:04d}", f"Person{i} Bulk", email=f"person{i}@bulk.example", tel=f"+1 404 555 {i:04d}", extra="NOTE:edited" if i == edit else "") for i in range(n))


def test_reimport_is_idempotent_and_an_edit_updates_one(services, store):
    started = time.perf_counter()
    first = services.apple_importer.import_text(many_cards(500))
    first_s = time.perf_counter() - started
    assert (first.created, first.failed, first.possible_duplicates) == (500, 0, 0)

    started = time.perf_counter()
    again = services.apple_importer.import_text(many_cards(500))
    again_s = time.perf_counter() - started
    assert (again.unchanged, again.created, again.updated) == (500, 0, 0)

    edited = services.apple_importer.import_text(many_cards(500, edit=7))
    assert (edited.updated, edited.unchanged, edited.created) == (1, 499, 0)
    assert store.count() == 500
    [contact] = store.list("person7@bulk.example")
    assert [n.value for n in contact.notes] == ["edited"]
    print(f"500 cards: first import {first_s:.2f}s, unchanged re-import {again_s:.2f}s")
    assert again_s < 60


def test_revisions_are_recorded_per_distinct_payload(services, store):
    import_vcard(services, card("rev", "Rev Person", email="rev@example.com"))
    import_vcard(services, card("rev", "Rev Person", email="rev@example.com"))
    import_vcard(services, card("rev", "Rev Person", email="rev2@example.com"))
    revisions = store.list_revisions("apple_icloud", "rev")
    assert len(revisions) == 2
    assert "rev@example.com" in revisions[0]["raw_payload"] and "rev2@example.com" in revisions[1]["raw_payload"]


def test_changed_phone_replaces_the_old_one_and_manual_email_survives(services, store):
    contact = import_vcard(services, card("swap", "Swap Person", email="swap@example.com", tel="+1 404 555 0001"))
    now = datetime.now(UTC)
    contact.emails.append(LabeledValue(value="added@manual.example", type="email", provenance=Provenance(source="manual", source_record_id=contact.contact_id, source_field="emails", imported_at=now)))
    store.upsert(contact)

    updated = import_vcard(services, card("swap", "Swap Person", email="swap@example.com", tel="+1 404 555 0002"))
    assert updated.contact_id == contact.contact_id
    assert [p.value for p in updated.phones] == ["+1 404 555 0002"]
    assert sorted(e.value for e in updated.emails) == ["added@manual.example", "swap@example.com"]
    assert store.list("555 0001") == []


def test_owned_scalar_removed_at_source_is_cleared(services):
    contact = import_vcard(services, card("nick", "Nick Person", extra="NICKNAME:Nicky\nTITLE:Engineer"))
    assert (contact.nickname, contact.organization.title) == ("Nicky", "Engineer")
    contact = import_vcard(services, card("nick", "Nick Person", extra="TITLE:Engineer"))
    assert contact.nickname is None and "nickname" not in contact.field_provenance
    assert contact.organization.title == "Engineer"


def test_manual_display_name_edit_then_source_change_opens_conflict(app, services, store):
    contact = import_vcard(services, card("manual", "Manual Person", email="manual@example.com"))
    client = api_client(app)
    edited = contact.model_dump(mode="json") | {"display_name": "Manny (edited in Weaver)"}
    assert client.post("/contacts", json={"contact": edited}).status_code == 200
    assert store.get(contact.contact_id).field_provenance["display_name"].source == "manual"

    report = services.apple_importer.import_text(card("manual", "Manual Q. Person", email="manual@example.com"))
    assert report.items[0].conflicts_opened == 1
    after = store.get(contact.contact_id)
    assert after.display_name == "Manny (edited in Weaver)"
    [conflict] = [c for c in after.conflicts if c.field == "display_name"]
    assert conflict.values == ["Manny (edited in Weaver)", "Manual Q. Person"]
    assert conflict.reason.endswith("changed a value set by a manual edit in Weaver")
    assert after.name.middle is None and after.name.first == "Manual"  # unrelated owned scalars still update

    # The same import again neither duplicates the conflict nor changes anything.
    again = services.apple_importer.import_text(card("manual", "Manual Q. Person", email="manual@example.com"))
    assert again.unchanged == 1
    assert len([c for c in store.get(contact.contact_id).conflicts if c.field == "display_name"]) == 1


def test_cross_source_match_flags_review_but_never_merges(services, store):
    apple = import_vcard(services, card("cross", "Cross Person", email="Cross@Example.com"))
    csv_text = "Name,Given Name,Family Name,E-mail 1 - Type,E-mail 1 - Value\nCross P,Cross,P,Home,cross@example.com\n"
    [google] = import_google(services, csv_text)

    assert google.contact_id != apple.contact_id
    assert google.link_state == "needs-review"
    assert store.get(apple.contact_id).link_state == "unlinked"
    assert store.count() == 2
    [review] = store.list_reviews("open")
    assert review.review_type == "merge"
    assert set(review.related_contact_ids) == {apple.contact_id, google.contact_id}
    assert review.payload["candidates"][0]["shared"] == [{"kind": "email", "value": "cross@example.com"}]


def test_full_snapshot_tombstones_missing_records_and_readding_clears_it(services, store):
    both = card("keep", "Keep Person", email="keep@example.com") + card("gone", "Gone Person", email="gone@example.com")
    gone_id = contacts_from(services, services.apple_importer.import_text(both))[1].contact_id

    report = services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com"), label="snapshot.vcf", full_snapshot=True)
    assert (report.unchanged, report.tombstoned) == (1, 1)
    gone = store.get(gone_id)
    assert gone is not None and [t.source_record_id for t in gone.tombstones] == ["gone"]
    [review] = store.list_reviews("open")
    assert review.review_type == "tombstone" and review.payload["import_label"] == "snapshot.vcf"

    # A second identical snapshot doesn't tombstone or queue it again.
    assert services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com"), full_snapshot=True).tombstoned == 0
    assert len(store.list_reviews("open")) == 1

    back = services.apple_importer.import_text(card("gone", "Gone Person", email="gone@example.com", extra="NOTE:back again"))
    assert back.updated == 1
    assert store.get(gone_id).tombstones == []


def test_reimporting_a_merged_losers_record_updates_the_winner(services, store):
    winner = import_vcard(services, card("win", "Winner Person", email="win@example.com"))
    loser = import_vcard(services, card("lose", "Loser Person", email="lose@example.com", tel="+1 404 555 0111"))
    merged = services.merger.merge_contacts([winner.contact_id, loser.contact_id])
    assert loser.contact_id == merged.contact_id or store.get(loser.contact_id).retention_state == "merged"
    survivor = merged.contact_id

    report = services.apple_importer.import_text(card("lose", "Loser Person", email="lose@example.com", tel="+1 404 555 0222"))
    assert (report.updated, report.created) == (1, 0)
    assert report.items[0].contact_id == survivor
    after = store.get(survivor)
    assert "+1 404 555 0222" in [p.value for p in after.phones]
    assert "+1 404 555 0111" not in [p.value for p in after.phones]
    assert store.count() == 1
