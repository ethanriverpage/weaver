from __future__ import annotations

import base64
import io
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.schemas.contact import AccountConfig, Contact, LabeledValue, Provenance
from app.services.sync.graph_fake import FakeGraph

FIXTURES = Path(__file__).resolve().parent / "fixtures"
OPERATOR_SCOPES = ("read", "write", "admin")


def microsoft_account(services, contacts: list[dict] | None = None, *, username: str = "ethan@pagetek.example", page_size: int = 50) -> tuple[AccountConfig, FakeGraph]:
    """A connected Microsoft mailbox backed by an in-memory FakeGraph (WEAVER_GRAPH_TRANSPORT=fake)."""
    account = services.store.upsert_account(AccountConfig(tenant_id="default", provider="microsoft", username=username, auth_mode="token", metadata={"ms_tenant_id": "fake-tenant"}))
    fake = services.microsoft_sync.fakes[account.account_id] = FakeGraph(contacts or [], page_size=page_size)
    return account, fake


def google_account(services, people: list[dict] | None = None, *, username: str = "ethan@gmail.example", page_size: int = 50):
    """A connected Google account backed by an in-memory FakeGooglePeople (WEAVER_GOOGLE_TRANSPORT=fake)."""
    from app.services.sync.people_fake import FakeGooglePeople

    account = services.store.upsert_account(AccountConfig(tenant_id="default", provider="google", username=username, auth_mode="token", metadata={"google_user_id": "g-1"}))
    fake = services.google_sync.fakes[account.account_id] = FakeGooglePeople(people or [], page_size=page_size)
    services.google_sync.sleep = lambda _s: None
    return account, fake


def _operator(app: FastAPI):
    services = app.state.services
    services.auth.bootstrap_defaults()  # idempotent; the lifespan may not have run yet
    return services


def bearer_headers(app: FastAPI, scopes: Iterable[str] = OPERATOR_SCOPES, label: str = "test") -> dict[str, str]:
    """Mint a real API token through AuthService (the same path as POST /admin/api-tokens)."""
    services = _operator(app)
    issued = services.auth.create_api_token(services.auth.operator_account_id, label, list(scopes))
    return {"Authorization": f"Bearer {issued.secret}"}


def api_client(app: FastAPI, scopes: Iterable[str] = OPERATOR_SCOPES) -> TestClient:
    """A TestClient that authenticates every request with a fresh API token."""
    return TestClient(app, headers=bearer_headers(app, scopes))


def carddav_headers(app: FastAPI, label: str = "test device") -> dict[str, str]:
    """Basic auth with a freshly issued CardDAV app password for the operator."""
    services = _operator(app)
    issued = services.auth.create_app_password(services.auth.operator_account_id, label)
    token = base64.b64encode(f"{issued.username}:{issued.secret}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def make_png_base64(size: tuple[int, int] = (1200, 1200), color: tuple[int, int, int] = (255, 0, 0)) -> tuple[str, int]:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode(), len(buffer.getvalue())


def sample_contact(name: str = "Ethan Page") -> Contact:
    now = datetime.now(UTC)
    contact = Contact(display_name=name, created_at=now, updated_at=now)
    contact.emails.append(LabeledValue(value="ethan@example.com", label="Work", type="email", provenance=Provenance(source="apple_icloud", source_record_id="apple-1", source_field="item1.EMAIL", label_field="item1.X-ABLabel", imported_at=now)))
    return contact


def contacts_from(services, report) -> list[Contact]:
    """The stored contacts an import report points at (asserting nothing failed)."""
    assert report.failed == 0, [item.error for item in report.items if item.error]
    return [services.store.get(contact_id) for contact_id in report.contact_ids]


def import_vcard(services, text: str, **kwargs) -> Contact:
    [contact] = contacts_from(services, services.apple_importer.import_text(text, **kwargs))
    return contact


def import_google(services, csv_text: str, **kwargs) -> list[Contact]:
    return contacts_from(services, services.google_importer.import_text(csv_text, **kwargs))


def import_graph(services, payloads: list[dict], **kwargs) -> list[Contact]:
    return contacts_from(services, services.graph_importer.import_contacts(payloads, **kwargs))


# ---------------------------------------------------------------------- round trips

_VOLATILE = {"contact_id", "created_at", "updated_at", "provenance", "field_provenance", "source_records", "raw_fields", "conflicts", "tombstones", "link_state", "retention_state", "merged_into"}


def canonical_view(contact: Contact) -> dict:
    """What a round trip must preserve: every canonical value, without ids, timestamps, provenance
    or source bookkeeping. Photo derivatives are compared by kind only (they are regenerated)."""

    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k not in _VOLATILE}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    view = strip(contact.model_dump(mode="json"))
    for photo in view["photos"]:
        photo.pop("params", None)
        photo["artifacts"] = [a["kind"] for a in photo["artifacts"]]
    return view


def turn_on(app, job) -> dict:
    """What the console does: look at the preview, then turn the job on."""
    client = api_client(app)
    preview = client.post(f"/admin/sync/jobs/{job.job_id}/preview")
    assert preview.status_code == 200, preview.text
    turned = client.post(f"/admin/sync/jobs/{job.job_id}/turn-on", json={"plan_key": preview.json()["plan_key"]})
    assert turned.status_code == 200, turned.text
    assert turned.json()["mode"] == "on"
    return preview.json()


def just_before_writing(services, change) -> None:
    """Have `change` happen once, between the next export's plan and its writes."""
    engine = services.microsoft_sync.engine  # every connector shares it
    execute = engine.execute

    def changed_first(*args, **kwargs):
        engine.execute = execute
        change()
        return execute(*args, **kwargs)

    engine.execute = changed_first
