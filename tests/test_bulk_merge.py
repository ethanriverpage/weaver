"""Bulk merge: duplicate reviews whose contacts have the same name are merged together; the rest wait."""

from __future__ import annotations

from app.core.names import name_key
from tests.helpers import api_client, import_vcard, sample_contact


def card(uid: str, fn: str, n: str | None, *phones: str) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}"]
    if n is not None:
        lines.append(f"N:{n}")
    lines += [f"TEL:{p}" for p in phones]
    return "\r\n".join([*lines, "END:VCARD"]) + "\r\n"


def open_merges(services):
    return [r for r in services.store.list_reviews("open") if r.review_type == "merge"]


def test_name_key_ignores_case_accents_middle_names_and_suffixes():
    def key(display, first=None, last=None):
        contact = sample_contact(display)
        contact.name.first, contact.name.last = first, last
        return name_key(contact)

    assert key("x", "Francis", "Lund, Jr") == key("Francis Lund") == ("francis", "lund")
    assert key("Zoë Ann O'Brien") == key("zoe obrien") == ("zoe", "obrien")
    assert key("Nell") == key("nell") == ("nell", "") != key("Nell Smith")
    assert key("") is None and key("AAMkADJkMTNlMTI0LTdkOGQtNDVmMi04Y2E0") is None


def test_preview_then_merge_only_matching_names(app, services):
    import_vcard(services, card("i1", "Thomas Finch", "Finch;Thomas;;;", "+14705550101"))
    import_vcard(services, card("o1", "Thomas J. Finch", "Finch;Thomas;J.;;", "+1 (470) 555-0101"))
    import_vcard(services, card("i2", "Janet Tolliver", "Tolliver;Janet;;;", "+14045550172"))
    import_vcard(services, card("o2", "Pete Calloway", "Calloway;Pete;;;", "404-555-0172"))
    import_vcard(services, card("o3", "AAMkADJk", None, "+14045550199"))
    import_vcard(services, card("i3", "Sara Lindqvist", "Lindqvist;Sara;;;", "+14045550199"))
    import_vcard(services, card("i4", "Joe", None, "+14045550123"))
    import_vcard(services, card("o4", "Joe Barlowe", "Barlowe;Joe;;;", "+14045550123"))
    import_vcard(services, card("i5", "Nell", None, "+14045550124"))
    import_vcard(services, card("o5", "Nell", None, "404-555-0124"))
    assert len(open_merges(services)) == 5
    client = api_client(app)

    preview = client.post("/admin/reviews/merge-matching").json()
    assert preview["dry_run"] and sorted(r["display_name"] for r in preview["reviews"]) == ["Nell", "Thomas J. Finch"]
    assert preview["left_for_review"] == 3 and len(open_merges(services)) == 5  # nothing merged

    done = client.post("/admin/reviews/merge-matching?dry_run=false").json()
    assert done["merged"] == 2 and done["remaining"] == 0 and done["left_for_review"] == 3
    left = {services.store.get(r.related_contact_ids[0]).display_name for r in open_merges(services)}
    assert left == {"Pete Calloway", "Sara Lindqvist", "Joe Barlowe"}
    merged = [r for r in services.store.list_reviews("resolved") if r.chosen_action == "merge"]
    assert len(merged) == 2 and all(r.actor and "Bulk merge" in r.resolution_note for r in merged)


def test_one_person_three_times_and_the_limit(app, services):
    for i, fmt in enumerate(["+16785550132", "(678) 555-0132", "678.555.0132"]):
        import_vcard(services, card(f"m{i}", "Marla Pender", "Pender;Marla;;;", fmt))
    import_vcard(services, card("k1", "Kai Underhill", "Underhill;Kai;;;", "+19165550157"))
    import_vcard(services, card("k2", "Kai Underhill", "Underhill;Kai;;;", "916-555-0157"))
    assert len(open_merges(services)) == 3
    client = api_client(app)

    first = client.post("/admin/reviews/merge-matching?dry_run=false&limit=1").json()
    assert first["merged"] == 1 and first["remaining"] == 2
    rest = client.post("/admin/reviews/merge-matching?dry_run=false").json()
    assert rest["remaining"] == 0 and open_merges(services) == []
    actives = services.store.list()
    assert sorted(c.display_name for c in actives) == ["Kai Underhill", "Marla Pender"]
    [marla] = [c for c in actives if c.display_name == "Marla Pender"]
    assert len(marla.phones) == 1  # three spellings, one number
