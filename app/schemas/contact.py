from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import AliasChoices, Field, model_validator

from app.schemas.base import Schema

_YEAR_1604 = re.compile(r"^1604-?(\d{2})-?(\d{2})(?!\d)")


class Provenance(Schema):
    source: str
    source_record_id: str
    source_field: str
    imported_at: datetime
    label_field: str | None = None


class LabeledValue(Schema):
    value: str
    label: str | None = None
    type: str
    is_primary: bool = False
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class Name(Schema):
    prefix: str | None = None
    first: str | None = None
    middle: str | None = None
    last: str | None = None
    suffix: str | None = None
    phonetic_first: str | None = None
    phonetic_middle: str | None = None
    phonetic_last: str | None = None


class Organization(Schema):
    company: str | None = None
    department: str | None = None
    title: str | None = None


class Address(Schema):
    po_box: str | None = None
    extended: str | None = None
    street: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None
    country_code: str | None = None  # ISO 3166 alpha-2, from Apple's X-ABADR
    label: str | None = None
    type: str = "address"
    is_primary: bool = False
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class Relationship(Schema):
    value: str
    label: str | None = None
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class Event(Schema):
    kind: str  # birthday | anniversary | alternate_birthday | deceased | custom
    value: str
    omit_year: bool = False
    label: str | None = None
    calendar: str | None = None  # non-Gregorian calendar for alternate birthdays, e.g. "chinese"
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value

    @model_validator(mode="before")
    @classmethod
    def _no_year(cls, data: Any) -> Any:
        """1604 is how Apple and Outlook write "no year". iCloud often leaves out the flag that says so,
        so the year alone decides, for new imports and for dates stored before this rule."""
        if isinstance(data, dict) and not data.get("calendar") and (match := _YEAR_1604.match(str(data.get("value") or ""))):
            return {**data, "value": f"--{match[1]}-{match[2]}", "omit_year": True}
        return data


class ServiceHandle(Schema):
    """A social profile (X-SOCIALPROFILE) or instant-messaging handle (IMPP)."""

    value: str
    service: str | None = None
    username: str | None = None
    label: str | None = None
    is_primary: bool = False
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class CustomField(Schema):
    """A free key/value about a contact ("Dietary": "vegan", "Shirt size": "M")."""

    key: str
    value: str
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class PastOrganization(Schema):
    """A job the contact used to have. `organization` is the current one. `start` and
    `end` are `YYYY`, `YYYY-MM` or `YYYY-MM-DD`."""

    company: str | None = None
    title: str | None = None
    department: str | None = None
    start: str | None = None
    end: str | None = None
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class Note(Schema):
    value: str
    provenance: Provenance
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value


class MediaArtifact(Schema):
    artifact_id: str = Field(default_factory=lambda: str(uuid4()))
    kind: Literal["original", "exchange_safe"]
    mime_type: str | None = None
    value: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance | None = None


class Photo(Schema):
    value: str  # base64 bytes; empty when the photo is only a remote `uri`
    params: dict[str, Any] = Field(default_factory=dict)
    size_bytes: int
    provenance: Provenance | None = None
    also_from: list[Provenance] = Field(default_factory=list)  # other sources with the same value
    mime_type: str | None = None
    width: int | None = None
    height: int | None = None
    uri: str | None = None  # remote photo reference (never fetched automatically)
    artifacts: list[MediaArtifact] = Field(default_factory=list)


class RawField(Schema):
    group: str | None = None
    name: str
    params: dict[str, Any] = Field(default_factory=dict)
    value: str
    line: str
    # Which source record the line came from, so re-importing that record replaces exactly its lines.
    source: str | None = None
    source_record_id: str | None = None


class SourceRecord(Schema):
    source: str
    source_record_id: str
    raw_payload: str
    imported_at: datetime
    etag: str | None = None
    change_key: str | None = None
    sync_cursor: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Conflict(Schema):
    conflict_id: str = Field(default_factory=lambda: str(uuid4()))
    field: str
    values: list[str]
    # Where each value came from, aligned with `values` (None when unknown, e.g. a manual edit made
    # before provenance existed). Resolving a conflict hands the field to the chosen value's source.
    value_sources: list[Provenance | None] = Field(default_factory=list)
    reason: str
    winner_source: str | None = None
    status: Literal["open", "resolved", "ignored"] = "open"
    resolution_note: str | None = None
    resolved_at: datetime | None = None
    resolved_by: str | None = None


class Suppression(Schema):
    """A source's value you removed or replaced in Weaver. Re-importing that source record
    while it still has the value doesn't bring it back: the record is treated like a mirror base,
    not a fresh import. Once the record drops the value, the suppression goes, so a value the
    source adds again later is taken as new."""

    field: str  # a list field ("emails"), a scalar path ("organization.title"), or "tags"
    source: str
    source_record_id: str
    value: str  # list items: the value's identity (values.value_key, as JSON); scalars: the source's value
    at: datetime


class Tombstone(Schema):
    source: str
    source_record_id: str
    source_deleted_at: datetime
    source_deleted_by_sync_run: str | None = None
    weaver_retention_state: Literal["tombstoned", "retained", "purged"] = "tombstoned"


class Contact(Schema):
    contact_id: str = Field(default_factory=lambda: str(uuid4()))
    display_name: str | None = None
    name: Name = Field(default_factory=Name)
    organization: Organization = Field(default_factory=Organization)
    emails: list[LabeledValue] = Field(default_factory=list)
    phones: list[LabeledValue] = Field(default_factory=list)
    addresses: list[Address] = Field(default_factory=list)
    urls: list[LabeledValue] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    notes: list[Note] = Field(default_factory=list)
    photos: list[Photo] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    nickname: str | None = None
    kind: Literal["individual", "org"] = "individual"
    social_profiles: list[ServiceHandle] = Field(default_factory=list)
    im_handles: list[ServiceHandle] = Field(default_factory=list)
    pronouns: dict[str, Any] | None = None
    addressing_grammar: dict[str, Any] | None = None
    # Profile fields. The date of death, when known, is an event of kind "deceased".
    gender: str | None = None
    deceased: bool = False
    how_we_met: str | None = None
    food_preferences: str | None = None
    custom_fields: list[CustomField] = Field(default_factory=list)
    past_organizations: list[PastOrganization] = Field(default_factory=list)
    # Dotted scalar path (e.g. "name.middle", "organization.company") -> where its current value came
    # from. Re-importing a source record overwrites only the scalars that record owns; a change to a
    # scalar owned by another source (or edited in Weaver) becomes a conflict instead.
    field_provenance: dict[str, Provenance] = Field(default_factory=dict)
    # Source values edited or removed by hand, so a re-import doesn't restore them (see Suppression).
    suppressed: list[Suppression] = Field(default_factory=list)
    # Change counter value of the contact's last write (CardDAV sync-collection). Stored as a column,
    # never in the canonical JSON.
    sync_seq: int = Field(default=0, exclude=True)
    # When the latest interaction with this person happened. A column kept up to date by
    # interaction writes, never in the canonical JSON.
    last_interaction_at: datetime | None = None
    # Keep in touch: be in touch at least every N days. A column set with
    # PUT /contacts/{id}/keep-in-touch; contact writes never change it, and it never syncs.
    keep_in_touch_days: int | None = None
    # Archived: left out of the default contact list, dates, keep in touch and
    # reminders, but still served and synced. A column, set with POST /contacts/{id}/archive.
    archived_at: datetime | None = None
    link_state: Literal["unlinked", "auto-linked", "needs-review"] = "unlinked"
    # active: shown everywhere. merged: folded into `merged_into` (kept for unmerge, hidden from
    # lists and CardDAV). deleted: removed by an approved tombstone review (hidden, restorable).
    retention_state: Literal["active", "merged", "deleted"] = "active"
    merged_into: str | None = None
    source_records: list[SourceRecord] = Field(default_factory=list)
    raw_fields: list[RawField] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    tombstones: list[Tombstone] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SyncRun(Schema):
    sync_run_id: str = Field(default_factory=lambda: str(uuid4()))
    source_system: str
    direction: str
    started_at: datetime
    completed_at: datetime | None = None
    status: Literal["running", "completed", "failed"]
    cursor: str | None = None
    delta_token: str | None = None
    records_seen: int = 0
    records_created: int = 0
    records_updated: int = 0
    records_conflicted: int = 0
    records_tombstoned: int = 0
    error_summary: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class SyncRunItem(Schema):
    item_id: str = Field(default_factory=lambda: str(uuid4()))
    sync_run_id: str
    source_record_id: str
    contact_id: str | None = None
    status: str
    action: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SyncJob(Schema):
    job_id: str = Field(default_factory=lambda: str(uuid4()))
    name: str
    source_system: str
    direction: str = "import"
    enabled: bool = True
    schedule_minutes: int = 60
    config: dict[str, Any] = Field(default_factory=dict)
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    locked_at: datetime | None = None
    # Lease: a worker owns the job until `lease_expires_at`; after that anyone may take it over.
    lease_expires_at: datetime | None = None
    locked_by: str | None = None
    attempts: int = 0  # consecutive failures
    max_attempts: int = 5
    last_error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Carried between runs by the job's runner (e.g. the Graph deltaLink); not user config.
    state: dict[str, Any] = Field(default_factory=dict)


class SyncJobRun(Schema):
    job_run_id: str = Field(default_factory=lambda: str(uuid4()))
    job_id: str
    sync_run_id: str | None = None
    started_at: datetime
    completed_at: datetime | None = None
    status: Literal["running", "completed", "failed"]
    trigger: Literal["scheduler", "operator", "manual"] = "operator"
    records_seen: int = 0
    records_changed: int = 0
    error_summary: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AddressBook(Schema):
    """A CardDAV address book: every active contact, or only those with `tag` (case-insensitive)."""

    book_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    display_name: str = Field(min_length=1, max_length=100)
    tag: str | None = None
    description: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class MergeEvent(Schema):
    """Audit row for a merge, holding everything needed to undo it."""

    merge_event_id: str = Field(default_factory=lambda: str(uuid4()))
    winner_id: str
    loser_ids: list[str]
    # Every contact involved, exactly as it was before the merge (children included).
    snapshots: list[dict[str, Any]]
    merged_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    actor: str | None = None
    review_id: str | None = None
    unmerged_at: datetime | None = None
    unmerged_by: str | None = None
    # contact_id -> {"interactions": [...], "journal": [...]} before the merge.
    links: dict[str, dict[str, list[str]]] = Field(default_factory=dict)


class SharedIdentifier(Schema):
    """A phone number or email many people have (an office line, info@): kept on contacts, but never
    taken as a sign that two contacts are the same person."""

    kind: Literal["phone", "email"]
    value: str = Field(description="Normalized: E.164 for phones, lowercase for emails")
    note: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SharedIdentifierRequest(Schema):
    kind: Literal["phone", "email"]
    value: str = Field(min_length=1, max_length=320, description="As written anywhere; Weaver normalizes it")
    note: str | None = Field(default=None, max_length=200)


class SharedIdentifierSuggestion(Schema):
    kind: Literal["phone", "email"]
    value: str
    contact_count: int
    names: list[str] = Field(description="Up to five of the contacts that have it")


class SharedIdentifierList(Schema):
    items: list[SharedIdentifier]
    suggestions: list[SharedIdentifierSuggestion] = Field(description="Values that three or more different people have and that aren't marked shared yet")


class SharedIdentifierResult(Schema):
    identifier: SharedIdentifier
    reviews_updated: int = Field(description="Open duplicate reviews that dropped a contact matched only by this value")
    reviews_closed: int = Field(description="Open duplicate reviews with nothing else in common, resolved as not the same person")


class SignInSetup(Schema):
    """Whether signing in to a provider can work here: it needs an app registration's settings."""

    provider: Literal["microsoft", "google"]
    configured: bool
    settings: list[str] = Field(description="The environment variables it needs")
    guide: str = Field(description="The guide in Weaver's repository")


class BulkMergeCandidate(Schema):
    review_id: str
    display_name: str
    contact_count: int


class BulkMergeResult(Schema):
    dry_run: bool
    reviews: list[BulkMergeCandidate] = Field(description="Would be merged (dry run) or were merged")
    merged: int
    remaining: int = Field(description="Still eligible after this call (it merges at most `limit`); call again")
    settled: int = Field(default=0, description="Open duplicate reviews closed because another merge already joined their contacts")
    left_for_review: int = Field(description="Open duplicate reviews that don't qualify and wait for you")


class ReviewQueueItem(Schema):
    review_id: str = Field(default_factory=lambda: str(uuid4()))
    review_type: Literal["conflict", "merge", "tombstone", "sync_failure", "downstream_delete"]
    state: Literal["open", "resolved", "ignored"] = "open"
    reason: str
    related_contact_ids: list[str] = Field(default_factory=list)
    related_conflict_id: str | None = None
    related_sync_run_id: str | None = None
    chosen_action: str | None = None
    actor: str | None = None
    resolution_note: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    resolved_at: datetime | None = None


class TenantConfig(Schema):
    tenant_id: str
    name: str
    integrations: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AccountConfig(Schema):
    tenant_id: str
    provider: Literal["apple", "microsoft", "google", "weaver", "ics", "carddav"]
    account_id: str = Field(default_factory=lambda: str(uuid4()))
    username: str
    auth_mode: Literal["basic", "token", "service"]
    secret_ref: str | None = None
    secret_value: str | None = None
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AccountView(Schema):
    """An account as the API returns it: secrets are write-only."""

    account_id: str
    tenant_id: str
    provider: str
    username: str
    auth_mode: str
    secret_ref: str | None = None
    has_secret: bool = False
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, account: AccountConfig) -> AccountView:
        return cls(**account.model_dump(exclude={"secret_value"}), has_secret=bool(account.secret_value) or bool(account.secret_ref and account.secret_ref.startswith("env:")))


class ContactUpsertRequest(Schema):
    contact: Contact


class AppleImportRequest(Schema):
    raw_payload: str = Field(description="One or more vCards (a whole Apple Contacts export is fine)")
    # `source_record_id` is accepted for backwards compatibility; records are now keyed by each card's UID.
    label: str | None = Field(default=None, validation_alias=AliasChoices("label", "source_record_id"), description="Shown in the import report and source record metadata, e.g. the file name")
    full_snapshot: bool = Field(default=False, description="This is a complete export: tombstone (never delete) records of the same source that are missing from it")


class GoogleImportRequest(Schema):
    csv_payload: str
    label: str | None = Field(default=None, validation_alias=AliasChoices("label", "source_record_id"))


class TombstoneWriteRequest(Schema):
    source: str
    source_record_id: str
    source_deleted_at: datetime
    source_deleted_by_sync_run: str | None = None
    weaver_retention_state: Literal["tombstoned", "retained", "purged"] = "tombstoned"


class ContactMergeRequest(Schema):
    contact_ids: list[str] = Field(min_length=2)
    source_priority: list[str] = Field(default_factory=lambda: ["apple_icloud", "microsoft_365", "google"])
    conflict_policy: Literal["preserve", "prefer_authoritative"] = "preserve"


class ConflictResolutionRequest(Schema):
    status: Literal["resolved", "ignored"]
    winner_source: str | None = None
    # The value to keep: one of the conflict's values, or any custom value. Omitted: keep the current value.
    chosen_value: str | None = None
    resolved_by: str = "operator"
    resolution_note: str | None = None


class SyncJobCreateRequest(Schema):
    name: str
    source_system: str
    direction: str = "import"
    enabled: bool = True
    schedule_minutes: int = Field(default=60, ge=1)
    max_attempts: int = Field(default=5, ge=1, le=50)
    config: dict[str, Any] = Field(default_factory=dict)


class MergeOption(Schema):
    contact_id: str
    value: str
    source: str | None = None


class MergeDisagreement(Schema):
    """A field the contacts in a merge disagree on: pick the contact whose value wins."""

    field: str = Field(description="Dotted path, e.g. organization.company")
    options: list[MergeOption] = Field(description="One per distinct value, the suggested one first")
    default_contact_id: str = Field(description="The contact whose value is suggested: what most of them say, then merge priority (iCloud, Outlook, Google; newest first)")


class MergePlan(Schema):
    """What merging a duplicate review would involve: who, and what they disagree on."""

    contact_ids: list[str] = Field(description="The contacts to merge: the ones asked for, or those that look like the same person")
    left_out: list[str] = Field(description="The review's other contacts, which stay as they are")
    disagreements: list[MergeDisagreement]


class ReviewResolutionRequest(Schema):
    state: Literal["resolved", "ignored"]
    actor: str = "operator"
    # Resolving with one of these verbs acts on it (any other value only records the decision):
    # merge reviews "merge" | "keep_separate"; tombstone reviews "delete" | "keep";
    # conflict reviews "apply" (with chosen_value).
    chosen_action: str | None = None
    chosen_value: str | None = None
    resolution_note: str | None = None
    # merge only: field path -> the contact whose value wins. A field chosen here opens no conflict.
    field_choices: dict[str, str] | None = None
    # merge only: merge just these of the review's contacts (default: all of them). The others stay separate.
    contact_ids: list[str] | None = None


class TenantConfigRequest(Schema):
    tenant_id: str
    name: str
    integrations: dict[str, Any] = Field(default_factory=dict)


class AccountConfigRequest(Schema):
    tenant_id: str
    provider: Literal["apple", "microsoft", "google", "weaver", "ics", "carddav"]
    username: str
    auth_mode: Literal["basic", "token", "service"]
    secret_ref: str | None = None
    secret_value: str | None = None
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SyncJobUpdateRequest(Schema):
    """Change a job. Omitted fields keep their value; its type is fixed. Changing the direction to
    export or two-way needs an export scope in the config (tag, address_book or all_contacts)."""

    name: str | None = None
    direction: Literal["import", "export", "two_way"] | None = None
    enabled: bool | None = None
    schedule_minutes: int | None = Field(default=None, ge=1)
    max_attempts: int | None = Field(default=None, ge=1, le=50)
    config: dict[str, Any] | None = None
