from __future__ import annotations

import json
from datetime import UTC, datetime

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, insert, inspect, select, text

from app.core.storage import ContactStore
from app.db.migrate import alembic_config, current_revision, ensure_schema, head_revision
from app.db.tables import contacts_table, identifiers_table, metadata


def test_models_match_migrations(store):
    """tables.py and the migration chain must describe the same schema."""
    with store.engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection, opts={"compare_type": True}), metadata)
    assert diff == []


def test_suite_database_is_at_head(store):
    assert current_revision(store.engine) == head_revision()


def test_downgrade_to_base_and_upgrade_again(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'roundtrip.db'}"
    ensure_schema(url)
    config = alembic_config(url)
    command.downgrade(config, "base")
    engine = create_engine(url)
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}
    command.upgrade(config, "head")
    assert current_revision(engine) == head_revision()
    engine.dispose()


def test_pre_alembic_database_is_stamped_upgraded_and_backfilled(tmp_path):
    """A database made by the old `metadata.create_all` keeps its data and gains the new tables."""
    url = f"sqlite+pysqlite:///{tmp_path / 'legacy.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0001_baseline")
    engine = create_engine(url)
    now = datetime.now(UTC)
    prov = {"source": "apple_icloud", "source_record_id": "legacy", "source_field": "EMAIL", "imported_at": now.isoformat()}
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))  # what a create_all database looks like
        connection.execute(
            insert(contacts_table).values(
                contact_id="legacy-1",
                display_name="Legacy Person",
                canonical_json={"contact_id": "legacy-1", "display_name": "Legacy Person", "emails": [{"value": "Legacy@Example.com", "type": "email", "provenance": prov}], "phones": [{"value": "(404) 555-0142", "type": "tel", "provenance": prov}], "created_at": now.isoformat(), "updated_at": now.isoformat()},
                created_at=now,
                updated_at=now,
            )
        )

    assert ensure_schema(url) == head_revision()

    with engine.connect() as connection:
        identifiers = {(row.kind, row.value) for row in connection.execute(select(identifiers_table))}
    assert identifiers == {("email", "legacy@example.com"), ("phone", "+14045550142")}
    assert ContactStore(url).list("555-0142")[0].display_name == "Legacy Person"
    engine.dispose()


def test_0004_renames_duplicate_source_keys_and_backfills_revisions(tmp_path):
    """Early importers created a new contact per re-import, so the same source key could repeat."""
    from app.db.tables import raw_fields_table, source_record_revisions_table, source_records_table

    url = f"sqlite+pysqlite:///{tmp_path / 'm3.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0003_m1_auth")
    engine = create_engine(url)
    t1, t2 = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    with engine.begin() as connection:
        for contact_id, payload, when in (("c1", "BEGIN:VCARD\nFN:A\nEND:VCARD", t1), ("c2", "BEGIN:VCARD\nFN:A2\nEND:VCARD", t2), ("c3", "BEGIN:VCARD\nFN:A\nEND:VCARD", t2)):
            connection.execute(text("INSERT INTO contact_source_records (contact_id, source, source_record_id, raw_payload, imported_at, metadata_json) VALUES (:c, 'apple_icloud', 'dup', :p, :t, '{}')"), {"c": contact_id, "p": payload, "t": when.isoformat()})
        connection.execute(text("INSERT INTO contact_raw_fields (contact_id, field_name, params_json, field_value, line) VALUES ('c2', 'FN', '{}', 'A2', 'FN:A2')"))

    command.upgrade(config, "0004_m3_source_identity")

    with engine.connect() as connection:
        ids = connection.execute(select(source_records_table.c.contact_id, source_records_table.c.source_record_id).order_by(source_records_table.c.id)).all()
        revisions = connection.execute(select(source_record_revisions_table.c.source_record_id, source_record_revisions_table.c.raw_payload)).all()
        raw = connection.execute(select(raw_fields_table.c.source, raw_fields_table.c.source_record_id)).all()
    assert [tuple(r) for r in ids] == [("c1", "dup"), ("c2", "dup#dup-1"), ("c3", "dup#dup-2")]
    assert sorted(r[0] for r in revisions) == ["dup", "dup#dup-1", "dup#dup-2"]
    assert raw == [("apple_icloud", "dup#dup-1")]
    engine.dispose()


def test_0005_unlocks_stuck_jobs_and_keeps_contacts_active(tmp_path):
    """A job locked by the pre-lease code (crashed mid-run) would have stayed locked forever."""
    url = f"sqlite+pysqlite:///{tmp_path / 'm7.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0004_m3_source_identity")
    engine = create_engine(url)
    now = datetime.now(UTC).isoformat()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO sync_jobs (job_id, name, source_system, direction, enabled, schedule_minutes, config_json, locked_at, created_at, updated_at) VALUES ('j1', 'stuck', 'microsoft_365', 'import', 1, 60, '{}', :t, :t, :t)"), {"t": now})
        connection.execute(text("INSERT INTO contacts (contact_id, display_name, canonical_json, created_at, updated_at) VALUES ('c1', 'Old', '{}', :t, :t)"), {"t": now})

    command.upgrade(config, "0005_m7_jobs_and_merge")

    with engine.connect() as connection:
        job = connection.execute(text("SELECT locked_at, attempts, max_attempts FROM sync_jobs")).one()
        state = connection.execute(text("SELECT retention_state, merged_into FROM contacts")).one()
    assert tuple(job) == (None, 0, 5)
    assert tuple(state) == ("active", None)
    engine.dispose()


def test_0006_numbers_existing_contacts_for_carddav_sync(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'm5.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0005_m7_jobs_and_merge")
    engine = create_engine(url)
    with engine.begin() as connection:
        for contact_id, created in (("b", "2024-02-01T00:00:00+00:00"), ("a", "2024-01-01T00:00:00+00:00")):
            connection.execute(text("INSERT INTO contacts (contact_id, display_name, canonical_json, created_at, updated_at) VALUES (:id, 'x', '{}', :t, :t)"), {"id": contact_id, "t": created})

    command.upgrade(config, "0006_m5_carddav")

    with engine.connect() as connection:
        seqs = dict(connection.execute(text("SELECT contact_id, sync_seq FROM contacts")).all())
        counter = connection.execute(text("SELECT value FROM sync_state WHERE name = 'contacts'")).scalar_one()
    assert seqs == {"a": 1, "b": 2} and counter == 2
    engine.dispose()


def test_0007_drops_inline_graph_configs_and_disables_unconnected_jobs(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'm6.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0006_m5_carddav")
    engine = create_engine(url)
    now = datetime.now(UTC).isoformat()
    with engine.begin() as connection:
        for job_id, cfg in (("old", {"tenant_id": "t", "contacts": [{"id": "x"}]}), ("linked", {"account_id": "a1", "cursor": "c"})):
            connection.execute(text("INSERT INTO sync_jobs (job_id, name, source_system, direction, enabled, schedule_minutes, config_json, next_run_at, created_at, updated_at) VALUES (:id, 'j', 'microsoft_365', 'import', 1, 60, :cfg, :t, :t, :t)"), {"id": job_id, "cfg": json.dumps(cfg), "t": now})

    command.upgrade(config, "0007_m6_graph_sync")

    with engine.connect() as connection:
        rows = {r.job_id: r for r in connection.execute(text("SELECT job_id, enabled, config_json, state_json, last_error FROM sync_jobs"))}
    assert (rows["old"].enabled, json.loads(rows["old"].config_json)) == (0, {}) and "account_id" in rows["old"].last_error
    assert (rows["linked"].enabled, json.loads(rows["linked"].config_json), json.loads(rows["linked"].state_json)) == (1, {"account_id": "a1"}, {})
    engine.dispose()


def test_0008_backfills_search_text(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'm8.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0007_m6_graph_sync")
    engine = create_engine(url)
    now = datetime.now(UTC).isoformat()
    payload = {"display_name": "Zoë Adams", "organization": {"company": "Lantern & Finch"}, "phones": [{"value": "(404) 555-0142"}], "tags": ["VIP"]}
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO contacts (contact_id, display_name, canonical_json, created_at, updated_at) VALUES ('c1', 'Zoë Adams', :p, :t, :t)"), {"p": json.dumps(payload), "t": now})

    command.upgrade(config, "0008_m8_search_text")

    with engine.connect() as connection:
        searchable = connection.execute(text("SELECT search_text FROM contacts")).scalar_one()
    assert {"zoe adams", "lantern & finch", "4045550142", "vip"} <= set(searchable.split("\n"))
    engine.dispose()
