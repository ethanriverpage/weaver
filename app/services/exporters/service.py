"""Export targets: one place that knows each target's serializer, media type and file name."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from app.schemas.contact import Contact
from app.services.exporters.google_csv import GoogleCSVExporter
from app.services.exporters.microsoft_graph import MicrosoftGraphExporter
from app.services.exporters.vcard import VCardExporter


@dataclass(frozen=True, slots=True)
class ExportTarget:
    name: str
    media_type: str
    extension: str
    description: str


TARGETS = {
    "apple": ExportTarget("apple", "text/vcard; charset=utf-8", "vcf", "vCard 3.0 for Apple Contacts / iCloud"),
    "vcard": ExportTarget("vcard", "text/vcard; charset=utf-8", "vcf", "vCard 4.0 for DAVx5, Thunderbird and other RFC 6350 clients"),
    "google": ExportTarget("google", "text/csv; charset=utf-8", "csv", "Google Contacts CSV"),
    "microsoft": ExportTarget("microsoft", "application/json", "json", "Microsoft Graph contact resources"),
}


class UnknownExportTarget(ValueError):
    def __init__(self, target: str) -> None:
        super().__init__(f"Unknown export target {target!r}; expected one of {', '.join(TARGETS)}")


class ExportService:
    def __init__(self) -> None:
        self.apple = VCardExporter("apple")
        self.generic = VCardExporter("generic")
        self.microsoft = MicrosoftGraphExporter()
        self.google = GoogleCSVExporter()

    def target(self, name: str) -> ExportTarget:
        if name not in TARGETS:
            raise UnknownExportTarget(name)
        return TARGETS[name]

    def export_contact(self, contact: Contact, target: str) -> str | dict:
        """A vCard (`apple`, `vcard`), a CSV row as a dict (`google`) or a Graph payload (`microsoft`)."""
        self.target(target)
        if target == "apple":
            return self.apple.serialize(contact)
        if target == "vcard":
            return self.generic.serialize(contact)
        if target == "microsoft":
            return self.microsoft.serialize(contact)
        return self.google.serialize(contact)

    def render(self, contacts: Sequence[Contact], target: str) -> str:
        """The file body for one or many contacts."""
        self.target(target)
        if target == "apple":
            return self.apple.serialize_many(contacts)
        if target == "vcard":
            return self.generic.serialize_many(contacts)
        if target == "microsoft":
            return json.dumps([self.microsoft.serialize(c) for c in contacts], ensure_ascii=False, indent=2)
        return self.google.serialize_many(contacts)
