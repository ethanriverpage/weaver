"""Wires the store and services together. One `Services` instance per app (or script)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from app.core.activity_store import ActivityStore
from app.core.config import Settings
from app.core.ratelimit import RateLimiter
from app.core.storage import ContactStore
from app.services.activity import ActivityService
from app.services.agent import AgentService
from app.services.auth import AuthService
from app.services.backups import BackupService
from app.services.bulk_merge import BulkMergeService
from app.services.calendars import CalendarSyncService
from app.services.carddav import CardDAVService
from app.services.conflicts import ConflictService
from app.services.device_writes import DeviceWriter
from app.services.editing import ContactEditService
from app.services.exporters.service import ExportService
from app.services.google_auth import GoogleAuthService
from app.services.history import HistoryService
from app.services.importers.apple_vcard import AppleVCardImporter
from app.services.importers.google_csv import GoogleCSVImporter
from app.services.importers.microsoft_graph import MicrosoftGraphImporter
from app.services.ingest import IngestService
from app.services.media import MediaService
from app.services.microsoft_auth import MicrosoftAuthService
from app.services.notify import Notifier
from app.services.oidc import OIDCService
from app.services.profile_backfill import ProfileBackfill
from app.services.relationships import RelationshipService
from app.services.reminders import ReminderService
from app.services.review_actions import ReviewActionService
from app.services.reviews import ReviewQueueService
from app.services.shared_identifiers import SharedIdentifierService
from app.services.sync.activity import SyncActivityService
from app.services.sync.google import GooglePeopleService
from app.services.sync.icloud import CardDAVSyncService, ICloudSyncService
from app.services.sync.jobs import SyncJobService
from app.services.sync.merge import ContactMerger
from app.services.sync.microsoft import MicrosoftSyncService
from app.services.webhooks import WebhookService


@dataclass(slots=True)
class Services:
    settings: Settings
    store: ContactStore
    reviews: ReviewQueueService
    conflicts: ConflictService
    ingest: IngestService
    apple_importer: AppleVCardImporter
    profile_backfill: ProfileBackfill
    google_importer: GoogleCSVImporter
    graph_importer: MicrosoftGraphImporter
    exports: ExportService
    media: MediaService
    microsoft_sync: MicrosoftSyncService
    microsoft_auth: MicrosoftAuthService
    icloud_sync: ICloudSyncService
    google_auth: GoogleAuthService
    google_sync: GooglePeopleService
    merger: ContactMerger
    sync_jobs: SyncJobService
    review_actions: ReviewActionService
    shared_identifiers: SharedIdentifierService
    bulk_merge: BulkMergeService
    auth: AuthService
    carddav: CardDAVService
    activity: ActivityService
    reminders: ReminderService
    relationships: RelationshipService
    webhooks: WebhookService
    calendars: CalendarSyncService
    backups: BackupService
    oidc: OIDCService
    carddav_sync: CardDAVSyncService
    notifier: Notifier
    agent: AgentService
    edits: ContactEditService
    history: HistoryService
    sync_activity: SyncActivityService
    feed_limiter: RateLimiter


def build_services(settings: Settings, store: ContactStore | None = None) -> Services:
    store = store or ContactStore(settings.database_url, default_region=settings.default_region)
    reviews = ReviewQueueService(store)
    conflicts = ConflictService(store, reviews)
    ingest = IngestService(store, reviews)
    graph_importer = MicrosoftGraphImporter(ingest)
    exports = ExportService()
    media = MediaService()
    auth = AuthService(store, settings)
    microsoft_auth = MicrosoftAuthService(store, settings, auth.protect_account, auth.reveal_secret)
    microsoft_sync = MicrosoftSyncService(store, graph_importer, exports, conflicts, media, reviews, microsoft_auth, settings)
    merger = ContactMerger(store, reviews)
    apple_importer = AppleVCardImporter(ingest, media)
    google_importer = GoogleCSVImporter(ingest)
    icloud_sync = ICloudSyncService(store, apple_importer, ingest, auth.reveal_secret, exporter=exports, reviews=reviews, engine=microsoft_sync.engine)
    carddav_sync = CardDAVSyncService(store, apple_importer, ingest, auth.reveal_secret, exporter=exports, reviews=reviews, engine=microsoft_sync.engine)
    google_auth = GoogleAuthService(store, settings, auth.protect_account, auth.reveal_secret)
    google_sync = GooglePeopleService(store, google_auth, media, settings, microsoft_sync.engine)
    calendars = CalendarSyncService(store, ActivityStore(store), graph_client=microsoft_sync.client, reveal=auth.reveal_secret)
    sync_jobs = SyncJobService(store, microsoft_sync, reviews, lease=timedelta(minutes=settings.job_lease_minutes), icloud=icloud_sync, google=google_sync, calendars=calendars, carddav=carddav_sync)
    review_actions = ReviewActionService(store, reviews, merger, conflicts, allow_job_once=sync_jobs.allow_once)
    bulk_merge = BulkMergeService(store, review_actions, auto=settings.auto_merge)
    microsoft_sync.engine.after_import = bulk_merge.auto_merge  # one engine serves every connector
    activity = ActivityService(store)
    reminders = ReminderService(store, activity, settings.timezone)
    edits = ContactEditService(store, reviews)
    return Services(
        settings=settings,
        store=store,
        reviews=reviews,
        conflicts=conflicts,
        ingest=ingest,
        apple_importer=apple_importer,
        google_importer=google_importer,
        profile_backfill=ProfileBackfill(store, apple_importer, google_importer),
        graph_importer=graph_importer,
        exports=exports,
        media=media,
        microsoft_sync=microsoft_sync,
        microsoft_auth=microsoft_auth,
        icloud_sync=icloud_sync,
        google_auth=google_auth,
        google_sync=google_sync,
        merger=merger,
        sync_jobs=sync_jobs,
        review_actions=review_actions,
        shared_identifiers=SharedIdentifierService(store, review_actions),
        bulk_merge=bulk_merge,
        auth=auth,
        carddav=CardDAVService(store, settings, writer=DeviceWriter(store, apple_importer, ingest, microsoft_sync.engine)),
        activity=activity,
        reminders=reminders,
        notifier=Notifier(store, reminders, settings),
        agent=AgentService(store, activity),
        edits=edits,
        history=HistoryService(store),
        sync_activity=SyncActivityService(store, edits),
        relationships=RelationshipService(store, edits),
        calendars=calendars,
        backups=BackupService(store, settings.backup_dir),
        oidc=OIDCService(store, settings),
        carddav_sync=carddav_sync,
        webhooks=WebhookService(store, lambda: auth.secret_box, reviews, reminders, settings),
        feed_limiter=RateLimiter(settings.feed_rate_per_minute, 60),
    )
