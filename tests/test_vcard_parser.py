from __future__ import annotations

import pytest

from app.services.vcard.parser import VCardSyntaxError, parse_cards, split_unescaped, unescape
from tests.helpers import FIXTURES


def test_splits_cards_and_keeps_each_cards_exact_text():
    text = "garbage before\r\nBEGIN:VCARD\r\nVERSION:3.0\r\nFN:One\r\nEND:VCARD\r\n\r\nbegin:vcard\nVERSION:4.0\nFN:Two\nend:vcard\ntrailing"
    one, two = parse_cards(text)
    assert one.raw == "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:One\r\nEND:VCARD\r\n"
    assert two.raw == "begin:vcard\nVERSION:4.0\nFN:Two\nend:vcard\n"
    assert (one.index, two.index, one.version, two.version) == (0, 1, "3.0", "4.0")


def test_fixture_round_trips_byte_for_byte():
    text = (FIXTURES / "apple" / "avery-halloway.vcf").read_bytes().decode()
    [card] = parse_cards(text)
    assert card.raw == text
    assert len(card.first("PHOTO").value) > 900  # folded base64 joined back together


def test_unterminated_card_is_an_error():
    with pytest.raises(VCardSyntaxError, match="no END:VCARD"):
        parse_cards("BEGIN:VCARD\nFN:Half\n")


def test_unfolds_space_and_tab_continuations():
    [card] = parse_cards("BEGIN:VCARD\r\nNOTE:one \r\n two\r\n\tthree\r\nEND:VCARD\r\n")
    assert card.first("NOTE").text == "one twothree"


def test_params_quoted_repeated_and_bare():
    [card] = parse_cards(
        'BEGIN:VCARD\n'
        'item1.TEL;type=CELL;type=VOICE;type=pref:+1 404 555 0142\n'
        'EMAIL;TYPE="work,internet";X-NOTE="a;b:c":w@x.example\n'
        'TEL;HOME;FAX:+1 404 555 0100\n'
        'END:VCARD\n'
    )
    tel, email, fax = card.properties
    assert (tel.group, tel.types, tel.is_preferred) == ("item1", ["cell", "voice", "pref"], True)
    assert email.types == ["work", "internet"]
    assert email.param("X-NOTE") == "a;b:c"  # quoted ; and : don't split the line
    assert email.value == "w@x.example"
    assert fax.types == ["home", "fax"]  # vCard 2.1 bare parameters


def test_escapes_and_structured_values():
    [card] = parse_cards("BEGIN:VCARD\nADR:;;1 Main St\\; Unit 2\\nRear;Atlanta;GA;30301;USA\nNOTE:a\\, b\\\\c\\Nd\nCATEGORIES:Friends,Work\\,Play\nEND:VCARD\n")
    assert card.first("ADR").components() == ["", "", "1 Main St; Unit 2\nRear", "Atlanta", "GA", "30301", "USA"]
    assert card.first("NOTE").text == "a, b\\c\nd"
    assert card.first("CATEGORIES").list_values() == ["Friends", "Work,Play"]
    assert split_unescaped("a\\;b;c", ";") == ["a\\;b", "c"]
    assert unescape("x\\:y") == "x:y"


def test_vcard21_quoted_printable_with_charset_and_soft_breaks():
    [card] = parse_cards(
        "BEGIN:VCARD\r\nVERSION:2.1\r\n"
        "N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:M=C3=BCller;J=C3=BCrgen;;;\r\n"
        "NOTE;ENCODING=QUOTED-PRINTABLE;CHARSET=ISO-8859-1:Gr=FC=DFe=0D=0A=\r\nzweite Zeile\r\n"
        "TEL;CELL;PREF:+49 30 1234\r\n"
        "END:VCARD\r\n"
    )
    assert card.first("N").components()[:2] == ["Müller", "Jürgen"]
    assert card.first("NOTE").text == "Grüße\r\nzweite Zeile"
    assert card.first("TEL").types == ["cell", "pref"]


def test_group_labels_bind_to_their_item():
    [card] = parse_cards("BEGIN:VCARD\nitem2.EMAIL:b@x.example\nitem1.EMAIL:a@x.example\nitem1.X-ABLabel:Field Office\nitem2.X-ABLABEL:_$!<Other>!$_\nEND:VCARD\n")
    assert card.group_labels() == {"item1": "Field Office", "item2": "_$!<Other>!$_"}
