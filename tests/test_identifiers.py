from __future__ import annotations

import pytest

from app.core.identifiers import identifiers_from_canonical, normalize_email, normalize_phone


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+1 (404) 555-0142", "+14045550142"),
        ("(404) 555-0142", "+14045550142"),
        ("404.555.0142", "+14045550142"),
        ("tel:+44 20 7946 0018", "+442079460018"),
        ("+44 (0)20 7946 0018", "+442079460018"),
        ("ext 12", "12"),
        ("call me", None),
        ("", None),
    ],
)
def test_normalize_phone(raw, expected):
    assert normalize_phone(raw, "US") == expected


def test_normalize_phone_uses_default_region():
    assert normalize_phone("020 7946 0018", "GB") == "+442079460018"


@pytest.mark.parametrize(("raw", "expected"), [(" Avery@LanternFinch.Example ", "avery@lanternfinch.example"), ("mailto:x@y.example", "x@y.example"), ("not-an-email", None), (None, None)])
def test_normalize_email(raw, expected):
    assert normalize_email(raw) == expected


def test_identifiers_deduplicate_equivalent_values():
    payload = {"emails": [{"value": "A@x.example"}, {"value": "a@X.example"}], "phones": [{"value": "+1 404 555 0142"}, {"value": "(404) 555-0142"}]}
    assert identifiers_from_canonical(payload) == [("email", "a@x.example"), ("phone", "+14045550142")]
