"""Wipe the LOCAL database and fill it with synthetic data that exercises every console screen.

Usage (WEAVER_ENV=local, WEAVER_GRAPH_TRANSPORT=fake):
    uv run python scripts/seed_demo.py

The browser tests (tests/test_browser.py) seed the same data through `seed()`.

Everything comes from tests/fixtures (fictional people) plus a few made-up cards:
- Apple, Google and Outlook imports of the same person, so possible-duplicate reviews open;
- a conflict (an Apple re-import changes a title you edited in Weaver);
- a full-snapshot re-import that leaves a card out, so a deletion review opens;
- an Outlook import job (fake mailbox), a dry-run Outlook export job and a paused iCloud job;
- a group meeting, a call and two journal entries (one about nobody);
- a due reminder, a weekly one, and keep-in-touch cadences (one overdue);
- profile fields on Rowan (how you met, food, a custom field, a past job);
- Juno's card naming Rowan as a colleague, linked (so the Network page has a link and a shared meeting);
- a (paused) Outlook calendar job whose one meeting with Mara became an interaction;
- a CardDAV device password, an API token and a tag-filtered address book.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core.config import get_settings
from app.core.container import build_services
from app.db.migrate import ensure_schema
from app.schemas.activity import InteractionCreate, JournalCreate
from app.schemas.contact import AccountConfig, AddressBook, SyncJob
from app.schemas.reminders import ReminderCreate
from app.services.editing import MANUAL, ContactPatch, ItemInput, ListEdit
from app.services.ingest import mark_manual_edits
from app.services.relationships import AddRelationshipRequest
from app.services.sync.graph_fake import FakeGraph

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'

EXTRA_CARDS = [
    ('seed-rowan', 'Rowan Ashby', 'Ashby;Rowan;;;', 'Tidewater Instruments', 'rowan@tidewater.example', '+1 404 555 0110', 'work'),
    ('seed-juno', 'Juno Okafor', 'Okafor;Juno;;;', 'Kestrel Labs', 'juno@kestrel.example', '+1 404 555 0111', 'work'),
    ('seed-mara', 'Mara Lindqvist', 'Lindqvist;Mara;;;', '', 'mara@mail.example', '+1 404 555 0112', 'family'),
]


def card(uid: str, fn: str, n: str, org: str, email: str, tel: str, tag: str) -> str:
    lines = ['BEGIN:VCARD', 'VERSION:3.0', 'PRODID:-//Apple Inc.//iOS 18.2//EN', f'UID:{uid}', f'FN:{fn}', f'N:{n}']
    if org:
        lines.append(f'ORG:{org};')
    lines += [f'EMAIL;type=INTERNET;type=pref:{email}', f'TEL;type=CELL:{tel}', f'CATEGORIES:{tag}', 'END:VCARD']
    return '\r\n'.join(lines) + '\r\n'


def seed(svc) -> dict:
    """Fill an empty database. Returns the ids and one-time secrets a caller may need."""
    store = svc.store
    svc.auth.bootstrap_defaults()
    operator = svc.auth.operator_account_id

    # Apple: the fixture card plus a few more, as one "whole address book" export.
    avery_card = (FIXTURES / 'apple' / 'avery-halloway.vcf').read_text()
    extras = ''.join(card(*c) for c in EXTRA_CARDS)
    svc.apple_importer.import_text(avery_card + extras, label='Contacts.vcf', full_snapshot=True)
    # Google: the same person again, from a different export.
    svc.google_importer.import_text((FIXTURES / 'google' / 'contacts-export.csv').read_text(), label='contacts.csv')

    # A conflict: you edit Avery's title in Weaver, then Apple sends a different one.
    avery = next(c for c in store.list() if any(r.source == 'apple_icloud' for r in c.source_records) and 'Avery' in (c.display_name or ''))
    edited = avery.model_copy(deep=True)
    edited.organization.title = 'Chief Cartographer'
    store.upsert(mark_manual_edits(store.get(avery.contact_id), edited, datetime.now(UTC)))
    changed = avery_card.replace('TITLE:Principal Cartographer', 'TITLE:Head of Surveys')
    # Leaving Mara out of this full export opens a deletion review for her.
    svc.apple_importer.import_text(changed + ''.join(card(*c) for c in EXTRA_CARDS[:2]), label='Contacts (later).vcf', full_snapshot=True)

    # Outlook: a connected (fake) mailbox, imported by a job.
    mailbox = store.upsert_account(AccountConfig(tenant_id='default', provider='microsoft', username='you@example.com', auth_mode='token', metadata={'ms_tenant_id': 'fake-tenant', 'display_name': 'Work mailbox', 'connected_at': datetime.now(UTC).isoformat(), 'needs_reconnect': False}))
    svc.microsoft_sync.fakes[mailbox.account_id] = FakeGraph(json.loads((FIXTURES / 'microsoft' / 'contacts.json').read_text())['value'])
    svc.sync_jobs.create_job(SyncJob(job_id='job-outlook-import', name='Work Outlook', source_system='microsoft_365', direction='import', schedule_minutes=30, config={'account_id': mailbox.account_id}))
    svc.sync_jobs.run_job('job-outlook-import')
    # A linked relationship: Juno's card names Rowan as a colleague, linked to Rowan. Before
    # the export plans its writes.
    people = {c.display_name: c.contact_id for c in store.list()}
    svc.relationships.add(people['Juno Okafor'], AddRelationshipRequest(target_id=people['Rowan Ashby'], label='colleague'), MANUAL)
    # Its calendar: one meeting with Mara becomes an interaction; the other has
    # nobody you know and is left out.
    mailbox.scopes = [*mailbox.scopes, 'Calendars.Read'] if mailbox.scopes else ['openid', 'profile', 'offline_access', 'User.Read', 'Contacts.ReadWrite', 'Calendars.Read']
    store.upsert_account(mailbox)
    meeting_at = (datetime.now(UTC) - timedelta(days=3)).replace(hour=15, minute=0, second=0, microsecond=0)
    def _event(uid, subject, attendees):
        return {'iCalUId': uid, 'subject': subject, 'start': {'dateTime': meeting_at.strftime('%Y-%m-%dT%H:%M:%S.0000000'), 'timeZone': 'UTC'}, 'end': {'dateTime': (meeting_at + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S.0000000'), 'timeZone': 'UTC'}, 'location': {'displayName': 'Kestrel Labs'}, 'attendees': [{'emailAddress': {'address': a}} for a in attendees], 'organizer': {'emailAddress': {'address': 'you@example.com'}}, 'isAllDay': False, 'sensitivity': 'normal', 'isCancelled': False}
    svc.microsoft_sync.fakes[mailbox.account_id].events = [_event('seed-meeting-1', 'Calibration planning', ['mara@mail.example']), _event('seed-meeting-2', 'Vendor call', ['sales@unknown.example'])]
    svc.sync_jobs.create_job(SyncJob(job_id='job-outlook-calendar', name='Work calendar', source_system='microsoft_calendar', schedule_minutes=60, enabled=False, config={'account_id': mailbox.account_id}))
    svc.sync_jobs.run_job('job-outlook-calendar')
    # An export of the `work` contacts back to that mailbox: not turned on yet.
    svc.sync_jobs.create_job(SyncJob(job_id='job-outlook-export', name='Work contacts to Outlook', source_system='microsoft_365', direction='export', schedule_minutes=60, enabled=False, config={'account_id': mailbox.account_id, 'tag': 'work'}))
    svc.sync_jobs.run_job('job-outlook-export')

    # iCloud: an account and a paused job (running it would try the real iCloud).
    apple_id = svc.auth.protect_account(AccountConfig(tenant_id='default', provider='apple', username='ethan@icloud.example', auth_mode='basic', secret_value='abcd-efgh-ijkl-mnop'))
    apple_id = store.upsert_account(apple_id)
    svc.sync_jobs.create_job(SyncJob(job_id='job-icloud', name='iCloud', source_system='icloud_carddav', schedule_minutes=30, enabled=False, config={'account_id': apple_id.account_id}))

    # Interactions and journal entries: a group meeting, a call, and two notes.
    now = datetime.now(UTC)
    by_name = {c.display_name: c.contact_id for c in store.list()}
    rowan, juno = by_name['Rowan Ashby'], by_name['Juno Okafor']
    svc.activity.log_interaction(InteractionCreate(kind='meeting', title='Instrument review', summary='Walked through the new tide gauges. Rowan wants a field visit in the spring.', location='Tidewater Instruments', occurred_at=now - timedelta(days=10), ends_at=now - timedelta(days=10) + timedelta(hours=1)), logged_by='admin', source='manual', contact_ids=[rowan, juno])
    svc.activity.log_interaction(InteractionCreate(kind='call', summary='Caught up about the kitchen remodel.', occurred_at=now - timedelta(days=3)), logged_by='admin', source='manual', contact_ids=[avery.contact_id])
    svc.activity.add_entry(JournalCreate(body='Avery is mapping the **old river channels** this winter.', occurred_at=now - timedelta(days=2)), author='admin', contact_ids=[avery.contact_id])
    svc.activity.add_entry(JournalCreate(body='Plan a dinner for the cartography crowd in January.', occurred_at=now - timedelta(days=1)), author='admin')

    # Reminders and keep in touch: one due, one weekly general one; Juno is overdue.
    svc.reminders.create(ReminderCreate(message='Send Juno the survey photos', due_at=now - timedelta(hours=2), contact_id=juno), created_by='admin')
    svc.reminders.create(ReminderCreate(message='Back up the field notebooks', due_at=now + timedelta(days=4), recurrence='weekly'), created_by='admin')
    svc.reminders.set_keep_in_touch(juno, 7)
    svc.reminders.set_keep_in_touch(rowan, 30)

    # Profile fields: how you met Rowan, food, a custom field and a past job.
    profile = ContactPatch(
        set={'how_we_met': 'Tide-gauge workshop in Savannah, 2021', 'food_preferences': 'Vegetarian; loves Ethiopian', 'gender': 'female'},
        lists=[ListEdit(field='custom_fields', op='add', item=ItemInput(key='Field radio', value='Callsign KX4TDW')), ListEdit(field='past_organizations', op='add', item=ItemInput(company='Harbor Survey Co', title='Hydrographer', start='2014', end='2019-06'))],
    )
    svc.edits.edit(rowan, profile, MANUAL, store.get(rowan).sync_seq)

    store.upsert_address_book(AddressBook(book_id='work', display_name='Work', tag='work'))
    device = svc.auth.create_app_password(operator, "My iPhone")
    token = svc.auth.create_api_token(operator, 'Assistant', ['read', 'write'], expires_in_days=365)
    svc.reviews.ensure_conflict_reviews()
    return {'avery_id': avery.contact_id, 'mailbox_id': mailbox.account_id, 'app_password': device.secret, 'api_token': token.secret}


def main() -> None:
    settings = get_settings()
    if settings.environment not in {'local', 'test'}:
        raise SystemExit(f'Refusing to seed (and wipe) a {settings.environment!r} database; this script is for local dev only.')
    if settings.graph_transport != 'fake':
        raise SystemExit('Set WEAVER_GRAPH_TRANSPORT=fake: the seed uses an in-memory Outlook mailbox.')
    ensure_schema(settings.database_url)
    svc = build_services(settings)
    print(f'Wiping and seeding {svc.store.database_url}')
    svc.store.reset(force=True)
    result = seed(svc)
    print(f'Seeded {svc.store.count()} contacts, {svc.store.count_reviews("open")} open reviews.')
    print(f'Console: {settings.weaver_base_url}/console  ({settings.admin_username} / WEAVER_ADMIN_PASSWORD)')
    print(f'CardDAV: {settings.admin_username} / {result["app_password"]}')
    print(f'API token (Assistant): {result["api_token"]}')


if __name__ == '__main__':
    main()
