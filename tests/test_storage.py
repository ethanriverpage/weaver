from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import event

from app.core.storage import ContactStore
from app.schemas.contact import (
    Conflict,
    Contact,
    LabeledValue,
    Provenance,
    RawField,
    ReviewQueueItem,
    SourceRecord,
    SyncJob,
    SyncRun,
    Tombstone,
)
from tests.conftest import TEST_DATABASE_URL
from tests.helpers import api_client, import_vcard, sample_contact


def test_storage_persists_contacts_across_store_instances(services, store, tmp_database_url):
    db_url = tmp_database_url
    local_store = ContactStore(database_url=db_url)
    import_vcard(
        services,
        """BEGIN:VCARD
VERSION:3.0
FN:Ada Lovelace
N:Lovelace;Ada;;;
EMAIL:ada@example.com
END:VCARD
"""
    )

    contact = next(iter(store.list()))
    local_store.upsert(contact)

    second_store = ContactStore(database_url=db_url)
    loaded = second_store.get(contact.contact_id)
    assert loaded is not None
    assert loaded.display_name == "Ada Lovelace"
    assert loaded.emails[0].value == "ada@example.com"


def test_storage_separately_persists_source_records_raw_fields_media_conflicts_and_tombstones(services, store, tmp_database_url):
    db_url = tmp_database_url
    local_store = ContactStore(database_url=db_url)
    contact = import_vcard(
        services,
        """BEGIN:VCARD
VERSION:3.0
UID:dorothy
FN:Dorothy Vaughan
N:Vaughan;Dorothy;;;
EMAIL:dorothy@example.com
PHOTO;ENCODING=b:/9j/4AAQ
X-CUSTOM-THING:retain-me
END:VCARD
"""
    )
    contact.conflicts.append(
        Conflict(
            field="display_name",
            values=["Dorothy Vaughan", "Dottie Vaughan"],
            reason="manual test",
            winner_source="apple_icloud",
        )
    )
    contact.tombstones.append(
        Tombstone(
            source="apple_icloud",
            source_record_id="dorothy",
            source_deleted_at=datetime.now(UTC),
            weaver_retention_state="tombstoned",
        )
    )

    local_store.upsert(contact)
    loaded = ContactStore(database_url=db_url).get(contact.contact_id)

    assert loaded is not None
    assert loaded.source_records[0].source_record_id == "dorothy"
    assert any(field.name == "X-CUSTOM-THING" for field in loaded.raw_fields)
    assert loaded.photos[0].size_bytes > 0
    assert loaded.conflicts[0].field == "display_name"
    assert loaded.tombstones[0].source_record_id == "dorothy"


def test_reset_refuses_outside_test_env(tmp_database_url, monkeypatch):
    local_store = ContactStore(database_url=tmp_database_url)
    local_store.upsert(sample_contact("Keep Me"))
    monkeypatch.setenv("WEAVER_ENV", "local")

    with pytest.raises(RuntimeError, match="Refusing to reset"):
        local_store.reset()
    assert [contact.display_name for contact in local_store.list()] == ["Keep Me"]

    local_store.reset(force=True)
    assert local_store.list() == []


def test_suite_is_bound_to_a_throwaway_database(store):
    assert store.database_url == TEST_DATABASE_URL
    assert "data/weaver.db" not in store.database_url


def _person(name: str, *, emails: tuple[str, ...] = (), phones: tuple[str, ...] = ()) -> Contact:
    now = datetime.now(UTC)
    prov = Provenance(source="apple_icloud", source_record_id=f"rec-{name}", source_field="TEST", imported_at=now)
    contact = Contact(display_name=name, created_at=now, updated_at=now)
    contact.emails = [LabeledValue(value=value, type="email", provenance=prov) for value in emails]
    contact.phones = [LabeledValue(value=value, type="tel", provenance=prov) for value in phones]
    contact.source_records = [SourceRecord(source="apple_icloud", source_record_id=f"rec-{name}", raw_payload="x", imported_at=now)]
    contact.raw_fields = [RawField(name="X-TEST", value=name, line=f"X-TEST:{name}")]
    return contact


def test_search_matches_any_email_and_normalized_phone(store):
    store.upsert(_person("Avery Halloway", emails=("avery@lanternfinch.example", "aves@inbox.example"), phones=("+1 (404) 555-0142", "+44 20 7946 0018")))
    store.upsert(_person("Rowan Ellis", emails=("rowan@lanternfinch.example",), phones=("404-555-0177",)))

    def names(q):
        return [contact.display_name for contact in store.list(q)]

    assert names("aves@inbox") == ["Avery Halloway"]  # second email, not just the primary
    assert names("AVES@INBOX.EXAMPLE") == ["Avery Halloway"]
    assert names("7946 0018") == ["Avery Halloway"]  # second phone, different formatting
    assert names("(404) 555-0177") == ["Rowan Ellis"]
    assert names("lanternfinch") == ["Avery Halloway", "Rowan Ellis"]
    assert names("ellis") == ["Rowan Ellis"]
    assert names("100%") == []  # LIKE wildcards are escaped
    assert store.count("lanternfinch") == 2


def test_identifiers_follow_contact_updates(store):
    contact = store.upsert(_person("Avery", emails=("old@x.example",)))
    contact.emails[0].value = "new@x.example"
    store.upsert(contact)
    assert store.list("old@x") == []
    assert [c.contact_id for c in store.list("new@x")] == [contact.contact_id]


def test_list_loads_children_with_constant_query_count(store):
    for index in range(40):
        store.upsert(_person(f"Person {index:02d}", emails=(f"p{index}@x.example",)))
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", record)
    try:
        contacts = store.list()
    finally:
        event.remove(store.engine, "before_cursor_execute", record)

    assert len(contacts) == 40
    assert all(contact.source_records and contact.raw_fields for contact in contacts)
    assert len(statements) <= 6  # 1 contacts query + 1 per child table, independent of N


def test_pagination_is_stable_and_reports_total(store, app):
    for index in range(7):
        store.upsert(_person(f"Person {index}"))
    client = api_client(app)
    first = client.get("/contacts", params={"limit": 3})
    second = client.get("/contacts", params={"limit": 3, "offset": 3})
    third = client.get("/contacts", params={"limit": 3, "offset": 6})
    assert first.headers["X-Total-Count"] == "7"
    seen = [c["display_name"] for page in (first, second, third) for c in page.json()]
    assert seen == [f"Person {index}" for index in range(7)]
    assert client.get("/contacts", params={"limit": 5000}).status_code == 422


def test_conflict_lookup_and_open_without_review(store):
    contact = _person("Conflicted")
    contact.conflicts.append(Conflict(field="display_name", values=["a", "b"], reason="test"))
    store.upsert(contact)
    conflict_id = contact.conflicts[0].conflict_id
    assert store.find_contact_id_for_conflict(conflict_id) == contact.contact_id
    assert store.find_contact_id_for_conflict("missing") is None
    assert [c.conflict_id for _, c in store.list_open_conflicts_without_review()] == [conflict_id]
    assert [(cid, name) for cid, name, _ in store.list_conflicts("open")] == [(contact.contact_id, "Conflicted")]


def test_operational_upserts_update_in_place(store):
    job = SyncJob(job_id="job-1", name="first", source_system="microsoft_365")
    store.upsert_sync_job(job)
    job.name = "renamed"
    store.upsert_sync_job(job)
    assert [(j.job_id, j.name) for j in store.list_sync_jobs()] == [("job-1", "renamed")]

    review = ReviewQueueItem(review_type="merge", reason="r")
    store.upsert_review(review)
    review.state = "resolved"
    store.upsert_review(review)
    assert store.count_reviews() == 1 and store.count_reviews("resolved") == 1

    run = SyncRun(sync_run_id="run-1", source_system="microsoft_365", direction="import", started_at=datetime.now(UTC), status="running")
    store.upsert_sync_run(run, [])
    run.status = "completed"
    store.upsert_sync_run(run)  # items=None keeps existing items untouched
    assert store.count_sync_runs() == 1 and store.list_sync_runs()[0].status == "completed"


def test_datetimes_round_trip_as_aware_utc(store):
    naive = datetime(2026, 1, 2, 3, 4, 5)
    store.upsert_sync_job(SyncJob(job_id="tz", name="tz", source_system="x", created_at=naive, updated_at=naive, next_run_at=datetime(2026, 1, 2, 9, 0, tzinfo=UTC)))
    job = store.get_sync_job("tz")
    assert job.created_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert job.next_run_at.tzinfo is not None
