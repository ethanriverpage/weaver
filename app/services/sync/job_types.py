"""Sync job types: what each `source_system` is, how its config is validated, and whether
it can run yet.

Configs are strict (`extra="forbid"`): a job holds only references such as `account_id`, never a
token or password. Secrets live encrypted on the account (`/admin/accounts`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _TwoWayConfig(_Config):
    """What every two-way connector's job shares.

    The job's `direction` is `import`, `export` or `two_way`. Export needs a scope, so a whole CRM
    is never pushed somewhere by accident: `tag`, an `address_book` (its tag), or
    `all_contacts: true`. Nothing is written until `apply` is true, which turning the job on sets (`SyncJobService.turn_on`).
    """

    account_id: str
    tag: str | None = None
    address_book: str | None = None
    all_contacts: bool = False
    apply: bool = False
    # Storm protection: writes per run, and the share of linked records one run may change
    # before the circuit breaker pauses the job.
    max_writes: int = Field(default=500, ge=1, le=10_000)
    max_change_percent: int = Field(default=25, ge=1, le=100)

    def has_scope(self) -> bool:
        return bool(self.tag or self.address_book or self.all_contacts)


class MicrosoftJobConfig(_TwoWayConfig):
    """A job syncs one connected mailbox (`account_id`, from /integrations/microsoft/connect)."""

    folder_id: str | None = None  # a contact folder; default: the mailbox's main Contacts folder
    source_priority_override: list[str] | None = None


class ICloudJobConfig(_TwoWayConfig):
    """Sync one iCloud (or other CardDAV) address book. `account_id` is
    an `apple` account holding the Apple ID and an app-specific password."""

    server_url: str = "https://contacts.icloud.com/"
    addressbook_url: str | None = None  # default: the first address book discovery finds


class CardDAVJobConfig(_TwoWayConfig):
    """Any CardDAV server: Nextcloud, Fastmail, Radicale, Baïkal, … `account_id` is a
    `carddav` account (the login and an app password). `iCloud` jobs stay `icloud_carddav`."""

    server_url: str = Field(min_length=1, description="The server's address; discovery follows /.well-known/carddav")
    addressbook_url: str | None = None  # default: the first address book discovery finds
    dialect: Literal["auto", "apple", "vcard"] = Field(default="auto", description="`apple` (vCard 3.0 with Apple labels), `vcard` (vCard 4.0), or `auto`: Apple for iCloud, 4.0 where the book advertises it, else 3.0")


class GooglePeopleJobConfig(_TwoWayConfig):
    """Sync one connected Google account's contacts over the People API. `account_id` is a
    `google` account from /integrations/google/connect."""


class _CalendarConfig(_Config):
    """What both calendar job types share: which meetings become interactions.

    Only meetings with at least one matched contact are kept, and only their title, time and
    location; the body is left out unless `keep_body`."""

    skip_private: bool = True
    skip_all_day: bool = True
    max_attendees: int | None = Field(default=25, ge=1, le=1000, description="Skip meetings with more attendees than this (a company all-hands)")
    keep_body: bool = False
    past_days: int = Field(default=90, ge=1, le=3650, description="How far back the first run reads")
    resync_days: int = Field(default=14, ge=1, le=365, description="How far back later runs re-read, to catch edits and cancellations")
    future_days: int = Field(default=0, ge=0, le=365, description="Also keep meetings up to this many days ahead (0: only ones that have started)")
    self_emails: list[str] = Field(default_factory=list, description="Your own addresses, never matched to a contact")


class MicrosoftCalendarJobConfig(_CalendarConfig):
    """Outlook meetings become interactions. `account_id` is a `microsoft` account connected
    with `calendar=true` (Calendars.Read)."""

    account_id: str
    calendar_id: str | None = None  # default: the mailbox's main calendar


class ICSCalendarJobConfig(_CalendarConfig):
    """Any calendar's secret ICS address. The address is a secret, so it lives encrypted on
    an `ics` account (`/admin/accounts`, `secret_value`), and the job names the account."""

    account_id: str


CALENDAR_JOB_CONFIGS: dict[str, type[_CalendarConfig]] = {"microsoft_calendar": MicrosoftCalendarJobConfig, "ics_calendar": ICSCalendarJobConfig}


@dataclass(frozen=True, slots=True)
class JobType:
    name: str
    config_model: type[_Config]
    available: bool
    available_in: str | None = None


JOB_TYPES: dict[str, JobType] = {
    "microsoft_365": JobType("microsoft_365", MicrosoftJobConfig, available=True),
    "icloud_carddav": JobType("icloud_carddav", ICloudJobConfig, available=True),
    "carddav": JobType("carddav", CardDAVJobConfig, available=True),
    "google_people": JobType("google_people", GooglePeopleJobConfig, available=True),
    "microsoft_calendar": JobType("microsoft_calendar", MicrosoftCalendarJobConfig, available=True),
    "ics_calendar": JobType("ics_calendar", ICSCalendarJobConfig, available=True),
}


class JobConfigError(ValueError):
    pass


DIRECTIONS = ("import", "export", "two_way")


def validate_job_config(source_system: str, config: dict[str, Any], *, require_available: bool = True, direction: str | None = None) -> dict[str, Any]:
    """The normalized config for a job type, or JobConfigError with a readable reason."""
    job_type = JOB_TYPES.get(source_system)
    if job_type is None:
        raise JobConfigError(f"Unknown job type {source_system!r}; expected one of {', '.join(sorted(JOB_TYPES))}")
    if require_available and not job_type.available:
        raise JobConfigError(f"{source_system} jobs can't run yet (arrives in {job_type.available_in})")
    try:
        model = job_type.config_model.model_validate(config)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}" for err in exc.errors())
        raise JobConfigError(f"Invalid {source_system} config: {problems}") from exc
    if isinstance(model, _CalendarConfig) and direction not in (None, "import"):
        raise JobConfigError(f"{source_system} jobs only import")
    if isinstance(model, _TwoWayConfig) and direction is not None:
        if direction not in DIRECTIONS:
            raise JobConfigError(f"{source_system} jobs run in direction {', '.join(DIRECTIONS)}, not {direction!r}")
        if direction != "import" and not model.has_scope():
            raise JobConfigError("An export needs a scope: set tag, address_book, or all_contacts: true")
    return model.model_dump(mode="json", exclude_none=True, exclude_defaults=False)
