"""vCard 2.1 / 3.0 / 4.0 tokenizer (RFC 2426, RFC 6350) for lossless import.

It deliberately does *not* map anything to the canonical model: it turns text into cards and
properties exactly as written, so importers can map what they understand and keep every original
line for what they don't.
"""

from __future__ import annotations

import quopri
import re
from dataclasses import dataclass, field

# Names whose value is text and may contain backslash escapes (everything except binary/URI/date values).
_NON_TEXT = {"PHOTO", "LOGO", "SOUND", "KEY", "BDAY", "ANNIVERSARY", "REV", "X-ABDATE", "TZ", "GEO"}
# vCard 2.1 bare parameters (`TEL;CELL;VOICE:`) are TYPE values.
_BARE_TYPE_PARAMS = True


@dataclass(slots=True)
class Property:
    group: str | None
    name: str  # upper-cased
    params: dict[str, list[str]]  # upper-cased keys; values as written, unquoted
    value: str  # decoded transfer encoding (quoted-printable), *not* unescaped
    line: str  # the unfolded logical line as written

    def param(self, key: str) -> str | None:
        values = self.params.get(key.upper())
        return values[0] if values else None

    @property
    def types(self) -> list[str]:
        """TYPE values lower-cased, with comma lists flattened (`TYPE=HOME,pref` and `type=home;type=pref`)."""
        return [t.strip().lower() for value in self.params.get("TYPE", []) for t in value.split(",") if t.strip()]

    @property
    def is_preferred(self) -> bool:
        return "pref" in self.types or self.param("PREF") is not None

    @property
    def text(self) -> str:
        """Value with text escapes removed (\\n, \\, , \\; , \\\\)."""
        return unescape(self.value)

    def components(self) -> list[str]:
        """Structured value (N, ADR, ORG, …) split on *unescaped* semicolons, each part unescaped."""
        return [unescape(part) for part in split_unescaped(self.value, ";")]

    def list_values(self) -> list[str]:
        """Comma-separated list value (CATEGORIES, NICKNAME) split on unescaped commas."""
        return [unescape(part).strip() for part in split_unescaped(self.value, ",") if part.strip()]


@dataclass(slots=True)
class Card:
    properties: list[Property] = field(default_factory=list)
    raw: str = ""  # the card's original text, BEGIN to END inclusive, byte-for-byte (line endings kept)
    index: int = 0  # position in the source file (0-based)

    @property
    def version(self) -> str | None:
        prop = self.first("VERSION")
        return prop.value.strip() if prop else None

    def first(self, name: str) -> Property | None:
        name = name.upper()
        return next((p for p in self.properties if p.name == name), None)

    def all(self, name: str) -> list[Property]:
        name = name.upper()
        return [p for p in self.properties if p.name == name]

    def group_labels(self) -> dict[str, str]:
        """Apple binds a label to a value by putting both in the same `itemN` group."""
        return {p.group: p.text for p in self.properties if p.group and p.name == "X-ABLABEL"}


class VCardSyntaxError(ValueError):
    pass


def parse_cards(text: str) -> list[Card]:
    """Split a .vcf payload into cards. Text outside BEGIN/END is ignored; an unterminated card raises."""
    physical = physical_lines(text, keepends=True)
    cards: list[Card] = []
    current: list[str] | None = None
    for raw_line in physical:
        stripped = raw_line.rstrip("\r\n")
        upper = stripped.strip().upper()
        if current is None:
            if upper == "BEGIN:VCARD":
                current = [raw_line]
            continue
        current.append(raw_line)
        if upper == "END:VCARD" and not raw_line[:1].isspace():
            cards.append(_parse_card("".join(current), len(cards)))
            current = None
    if current is not None:
        raise VCardSyntaxError(f"card {len(cards) + 1} has BEGIN:VCARD but no END:VCARD")
    return cards


def _parse_card(raw: str, index: int) -> Card:
    card = Card(raw=raw, index=index)
    for logical in _logical_lines(raw):
        if not logical.strip():
            continue
        prop = _parse_property(logical)
        if prop is None or prop.name in {"BEGIN", "END"}:
            continue
        card.properties.append(prop)
    return card


def _logical_lines(raw: str) -> list[str]:
    """Unfold continuation lines (leading space/tab) and quoted-printable soft breaks (`=` at EOL)."""
    lines: list[str] = []
    for physical in physical_lines(raw):
        if physical[:1] in (" ", "\t") and lines:
            lines[-1] += physical[1:]
        elif lines and _is_qp(lines[-1]) and lines[-1].endswith("="):
            lines[-1] = lines[-1][:-1] + physical
        else:
            lines.append(physical)
    return lines


_LINE_BREAK = re.compile(r"(\r\n|\r|\n)")


def physical_lines(text: str, *, keepends: bool = False) -> list[str]:
    """Split on CR, LF or CRLF only. `str.splitlines` would also split on U+2028, U+0085 and other
    Unicode separators, which are legal inside a vCard value."""
    parts = _LINE_BREAK.split(text)
    lines = []
    for i in range(0, len(parts), 2):
        content, end = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
        if content or end:
            lines.append(content + end if keepends else content)
    return lines


def _is_qp(line: str) -> bool:
    head = _split_head(line)[0] if ":" in line else line
    return "QUOTED-PRINTABLE" in head.upper()


def _split_head(line: str) -> tuple[str, str]:
    """Split at the first colon that isn't inside a double-quoted parameter value."""
    in_quotes = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            return line[:i], line[i + 1 :]
    raise VCardSyntaxError(f"property line has no value: {line[:60]!r}")


def _parse_property(line: str) -> Property | None:
    try:
        head, value = _split_head(line)
    except VCardSyntaxError:
        return None
    parts = _split_outside_quotes(head, ";")
    group, _, name = parts[0].rpartition(".")
    params: dict[str, list[str]] = {}
    for item in parts[1:]:
        if not item:
            continue
        if "=" in item:
            key, raw_values = item.split("=", 1)
            values = [v.strip().strip('"') for v in _split_outside_quotes(raw_values, ",")]
            params.setdefault(key.strip().upper(), []).extend(values)
        elif _BARE_TYPE_PARAMS:
            bare = item.strip()
            if bare.upper() in {"QUOTED-PRINTABLE", "BASE64", "B", "8BIT", "7BIT"}:
                params.setdefault("ENCODING", []).append(bare)
            else:
                params.setdefault("TYPE", []).append(bare)
    prop = Property(group=group or None, name=name.strip().upper(), params=params, value=value, line=line)
    encoding = (prop.param("ENCODING") or "").upper()
    if encoding == "QUOTED-PRINTABLE":
        charset = prop.param("CHARSET") or "utf-8"
        decoded = quopri.decodestring(value.encode("latin-1", errors="replace"))
        try:
            prop.value = decoded.decode(charset)
        except (LookupError, UnicodeDecodeError):
            prop.value = decoded.decode("utf-8", errors="replace")
    return prop


def _split_outside_quotes(text: str, sep: str) -> list[str]:
    parts, buf, in_quotes = [], [], False
    for ch in text:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == sep and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def split_unescaped(value: str, sep: str) -> list[str]:
    """Split on `sep` unless it is backslash-escaped; escapes are kept for `unescape` to handle."""
    parts, buf, i = [], [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            buf.append(value[i : i + 2])
            i += 2
            continue
        if ch == sep:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


_ESCAPE = re.compile(r"\\(.)", re.DOTALL)


def unescape(value: str) -> str:
    return _ESCAPE.sub(lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


def is_text_property(name: str) -> bool:
    return name.upper() not in _NON_TEXT
