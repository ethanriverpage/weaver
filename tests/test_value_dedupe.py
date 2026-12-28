"""One value, many owners: a value two sources share is stored once (app/services/values.py).

Before this, merging an Apple contact and an Outlook contact that shared an email kept the email
twice (once per source), and every export repeated it.
"""

from __future__ import annotations

from app.services.exporters.vcard import VCardExporter
from tests.helpers import import_graph, import_vcard


def apple_card(uid: str = "ada-1", *, emails=("Ada@Lantern.example",), phones=("+1 (404) 555-0142",), email_label: str | None = None) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", "FN:Ada Lovelace", "N:Lovelace;Ada;;;"]
    for index, email in enumerate(emails, start=1):
        if email_label:
            lines += [f"item{index}.EMAIL;type=INTERNET:{email}", f"item{index}.X-ABLabel:{email_label}"]
        else:
            lines.append(f"EMAIL;type=INTERNET;type=WORK:{email}")
    lines += [f"TEL;type=CELL:{phone}" for phone in phones]
    return "\r\n".join([*lines, "END:VCARD"]) + "\r\n"


def outlook(*, emails=("ada@lantern.example",), phones=("+1 404-555-0142",)) -> dict:
    return {"id": "graph-ada", "displayName": "Ada Lovelace", "givenName": "Ada", "surname": "Lovelace", "emailAddresses": [{"address": e, "name": e} for e in emails], "mobilePhone": phones[0] if phones else None, "businessPhones": list(phones[1:])}


def merged(services, *, apple: str | None = None, graph: dict | None = None):
    a = import_vcard(services, apple or apple_card())
    [o] = import_graph(services, [graph or outlook()])
    return services.merger.merge_contacts([a.contact_id, o.contact_id], actor="test")


def owners(item) -> list[str]:
    return [p.source for p in [item.provenance, *item.also_from]]


def test_a_merge_keeps_each_value_once_owned_by_every_source(services):
    contact = merged(services, graph=outlook(phones=("+1 404-555-0142", "+1 404 555 0142 x5")))
    [email] = contact.emails
    assert email.value == "Ada@Lantern.example"  # the higher-ranked source's spelling
    assert owners(email) == ["apple_icloud", "microsoft_365"]
    # Same number in two formats is one phone; an extension is a different number.
    assert [(p.value, owners(p)) for p in contact.phones] == [("+1 (404) 555-0142", ["apple_icloud", "microsoft_365"]), ("+1 404 555 0142 x5", ["microsoft_365"])]

    card = VCardExporter("apple").serialize(contact)
    assert card.lower().count("ada@lantern.example") == 1
    graph = services.exports.export_contact(contact, "microsoft")
    assert [e["address"].lower() for e in graph["emailAddresses"]] == ["ada@lantern.example"]
    assert sum(1 for line in card.splitlines() if "TEL" in line.split(":")[0]) == 2


def test_a_value_survives_while_any_source_still_has_it(services):
    contact = merged(services)
    store = services.store

    # Outlook drops the email: Apple still has it, so it stays (Apple only).
    import_graph(services, [outlook(emails=())])
    [email] = store.get(contact.contact_id).emails
    assert owners(email) == ["apple_icloud"]

    # Outlook has it again, then Apple drops it: it passes to Outlook rather than disappearing.
    import_graph(services, [outlook()])
    assert owners(store.get(contact.contact_id).emails[0]) == ["apple_icloud", "microsoft_365"]
    import_vcard(services, apple_card(emails=()))
    [email] = store.get(contact.contact_id).emails
    assert owners(email) == ["microsoft_365"]

    # Once neither has it, it's gone.
    import_graph(services, [outlook(emails=())])
    assert store.get(contact.contact_id).emails == []


def test_the_primary_source_still_updates_a_shared_value(services):
    contact = merged(services)
    import_vcard(services, apple_card(email_label="Studio"))
    [email] = services.store.get(contact.contact_id).emails
    assert (email.label, owners(email)) == ("Studio", ["apple_icloud", "microsoft_365"])

    # Re-importing the co-owner doesn't take the value over or duplicate it.
    import_graph(services, [outlook(phones=("+1 404-555-0142", "+1 404 555 0199"))])
    after = services.store.get(contact.contact_id)
    assert [(e.label, owners(e)) for e in after.emails] == [("Studio", ["apple_icloud", "microsoft_365"])]
    assert len(after.phones) == 2


def test_one_card_repeating_a_value_is_kept_as_written(services):
    contact = import_vcard(services, apple_card(emails=("ada@lantern.example", "ADA@lantern.example")))
    assert [e.value for e in contact.emails] == ["ada@lantern.example", "ADA@lantern.example"]


def test_removing_a_record_keeps_values_another_source_shares(services):
    from app.services.ingest import detach_record

    contact = merged(services, graph=outlook(phones=("+1 404-555-0142", "+1 404 555 0199")))
    detach_record(contact, "microsoft_365", "graph-ada")
    assert [(e.value, owners(e)) for e in contact.emails] == [("Ada@Lantern.example", ["apple_icloud"])]
    assert [p.value for p in contact.phones] == ["+1 (404) 555-0142"]  # the Outlook-only number went


def test_unmerge_restores_each_contact_with_its_own_values(services):
    contact = merged(services)
    restored = {c.contact_id: c for c in services.merger.unmerge(contact.contact_id, actor="test")}
    assert len(restored) == 2
    for each in restored.values():
        [email] = each.emails
        assert email.also_from == [] and len({email.provenance.source}) == 1
    assert {e.emails[0].provenance.source for e in restored.values()} == {"apple_icloud", "microsoft_365"}


def test_contacts_with_duplicates_from_before_heal_on_the_next_import(services):
    """Contacts merged before this change hold one item per source; a re-import folds them."""
    contact = merged(services)
    stale = contact.model_copy(deep=True)
    stale.emails = [e.model_copy(update={"also_from": []}) for e in contact.emails] + [contact.emails[0].model_copy(update={"provenance": contact.emails[0].also_from[0], "also_from": [], "value": "ada@lantern.example"})]
    services.store.upsert(stale)
    assert len(services.store.get(contact.contact_id).emails) == 2

    import_graph(services, [outlook(phones=("+1 404-555-0142", "+1 404 555 0100"))])
    [email] = services.store.get(contact.contact_id).emails
    assert owners(email) == ["apple_icloud", "microsoft_365"]
