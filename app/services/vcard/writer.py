"""vCard serializer core: the inverse of `parser.py`.

Escapes text values, quotes parameter values that need it, folds lines at 75 octets without
splitting a UTF-8 character, and ends every line with CRLF.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

FOLD_OCTETS = 75
CRLF = "\r\n"
_PARAM_SPECIAL = set(';:,')


def escape_text(value: str) -> str:
    """Escape a text value (RFC 6350 §3.4): backslash, comma, semicolon and line breaks."""
    value = value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    return value.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")


def structured(*components: str | None) -> str:
    """A structured value (N, ADR, ORG): each component escaped, joined with `;`."""
    return ";".join(escape_text(c or "") for c in components)


def text_list(values: Iterable[str]) -> str:
    """A comma list (CATEGORIES, NICKNAME), each value escaped."""
    return ",".join(escape_text(v) for v in values)


def param_value(value: str) -> str:
    value = value.replace('"', "'").replace("\r", " ").replace("\n", " ")
    return f'"{value}"' if any(ch in _PARAM_SPECIAL for ch in value) else value


class CardWriter:
    """Builds one card. `value` is written as given: escape text with the helpers above."""

    def __init__(self, version: str) -> None:
        self.version = version
        self.lines: list[str] = ["BEGIN:VCARD", f"VERSION:{version}"]
        self._groups = 0

    def next_group(self) -> str:
        self._groups += 1
        return f"item{self._groups}"

    def add(self, name: str, value: str, params: Sequence[tuple[str, str]] = (), group: str | None = None) -> None:
        head = f"{group}.{name}" if group else name
        for key, val in params:
            head += f";{key}={param_value(val)}"
        self.lines.append(f"{head}:{value}")

    def add_raw(self, line: str) -> None:
        """A logical line kept from the source, replayed verbatim (only folded)."""
        self.lines.append(line)

    def render(self) -> str:
        return "".join(fold(line) + CRLF for line in [*self.lines, "END:VCARD"])


def fold(line: str) -> str:
    """Fold a logical line so no physical line exceeds 75 octets (continuations start with a space)."""
    encoded = line.encode("utf-8")
    if len(encoded) <= FOLD_OCTETS:
        return line
    chunks: list[str] = []
    limit = FOLD_OCTETS
    current: list[str] = []
    size = 0
    for ch in line:
        width = len(ch.encode("utf-8"))
        if size + width > limit:
            chunks.append("".join(current))
            current, size, limit = [], 0, FOLD_OCTETS - 1
        current.append(ch)
        size += width
    chunks.append("".join(current))
    return (CRLF + " ").join(chunks)
