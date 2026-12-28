"""Google Contacts two-way over the People API.

Sync behaviour runs against FakeGooglePeople (in-memory, speaking connections + sync tokens,
etag-checked updateContact, contact groups and photos). The client's retry and error mapping and
the sign-in flow run against respx-mocked Google endpoints.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import ConfigurationError, Settings, validate_for_startup
from app.schemas.contact import SyncJob
from app.services.google_auth import GoogleAuthError
from app.services.google_people_mapping import parse_person, serialize
from app.services.sync.people import EtagMismatch, PeopleClient, SyncTokenExpired
from tests.helpers import api_client, google_account, import_vcard, just_before_writing, microsoft_account

ROWAN = {"names": [{"givenName": "Rowan", "familyName": "Ellis"}], "emailAddresses": [{"value": "rowan@example.com", "type": "work"}], "phoneNumbers": [{"value": "+1 404 555 0101", "type": "mobile"}], "userDefined": [{"key": "Shoe size", "value": "9"}]}


def vcard(uid: str, fn: str, *, email: str, tags: str = "Work", extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET;type=WORK:{email}", f"CATEGORIES:{tags}" if tags else "", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def jpeg(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (300, 300), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def two_way(services, account, **config) -> SyncJob:
    return services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="two_way", config={"account_id": account.account_id, "tag": "Work", "apply": True, **config}))


def run(services, job: SyncJob) -> dict[str, tuple]:
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


def writes(fake) -> list[tuple[str, str]]:
    return [r for r in fake.requests if r[0] != "GET"]


def linked(store, contact_id: str):
    return next(r for r in store.get(contact_id).source_records if r.source == "google_people")


@pytest.fixture
def google(services):
    account, fake = google_account(services, [ROWAN], page_size=1)
    return account, fake


# ---------------------------------------------------------------------- mapping


def test_mapping_round_trips_what_weaver_models():
    person = {
        "resourceName": "people/c1", "etag": "e1",
        "names": [{"honorificPrefix": "Dr.", "givenName": "Ada", "middleName": "B", "familyName": "Lovelace", "displayName": "Dr. Ada B Lovelace"}],
        "nicknames": [{"value": "Countess"}],
        "emailAddresses": [{"value": "ada@example.com", "type": "home", "metadata": {"primary": True}}, {"value": "ada@work.example", "type": "Lab"}],
        "phoneNumbers": [{"value": "+44 20 7946 0000", "type": "mobile"}],
        "addresses": [{"streetAddress": "12 St James's Sq", "city": "London", "postalCode": "SW1Y", "country": "UK", "countryCode": "GB", "type": "home"}],
        "organizations": [{"name": "Analytical Engines", "title": "Programmer", "department": "R&D"}],
        "birthdays": [{"date": {"month": 12, "day": 10}}],
        "events": [{"date": {"year": 1835, "month": 7, "day": 8}, "type": "anniversary"}],
        "relations": [{"person": "William King", "type": "spouse"}],
        "urls": [{"value": "https://ada.example", "type": "homePage"}],
        "imClients": [{"username": "ada", "protocol": "skype", "type": "home"}],
        "biographies": [{"value": "Met at the salon\r\nLoves engines"}],
        "memberships": [{"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}}, {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/starred"}}, {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/abc"}}],
        "userDefined": [{"key": "Shoe size", "value": "9"}],
    }
    parsed = parse_person(person, {"contactGroups/abc": "Family"})
    c = parsed.fragment
    assert (c.display_name, c.name.prefix, c.name.middle, c.nickname) == ("Dr. Ada B Lovelace", "Dr.", "B", "Countess")
    assert [(e.value, e.label, e.is_primary) for e in c.emails] == [("ada@example.com", "home", True), ("ada@work.example", "Lab", False)]
    assert c.addresses[0].country_code == "GB" and c.organization.department == "R&D"
    assert [(e.kind, e.value) for e in c.events] == [("birthday", "--12-10"), ("anniversary", "1835-07-08")]
    assert c.notes[0].value == "Met at the salon\nLoves engines" and c.tags == ["Starred", "Family"]
    assert parsed.record.etag == "e1" and parsed.record.metadata["user_defined"] == ["Shoe size"]
    assert any(r.name == "USERDEFINED" for r in c.raw_fields)
    assert [(f.key, f.value) for f in c.custom_fields] == [("Shoe size", "9")]  # a custom field

    out = serialize(c)
    assert out["userDefined"] == [{"key": "Shoe size", "value": "9"}] and out["_tags"] == ["Starred", "Family"]
    assert out["birthdays"] == [{"date": {"month": 12, "day": 10}}] and out["events"] == [{"date": {"year": 1835, "month": 7, "day": 8}, "type": "anniversary"}]
    again = parse_person({**out, "resourceName": "people/c1", "memberships": person["memberships"]}, {"contactGroups/abc": "Family"}).fragment
    assert [(a.street, a.city, a.country_code, a.label) for a in again.addresses] == [(a.street, a.city, a.country_code, a.label) for a in c.addresses]
    for field in ("emails", "phones", "relationships", "im_handles", "urls"):
        assert [x.value for x in getattr(again, field)] == [x.value for x in getattr(c, field)], field
    assert again.organization == c.organization and again.notes[0].value == c.notes[0].value


# ---------------------------------------------------------------------- import with sync tokens


def test_import_is_incremental_and_handles_deletes(services, store, google):
    account, fake = google
    job = services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="import", config={"account_id": account.account_id}))
    run(services, job)
    [rowan] = [c for c in store.list() if c.display_name == "Rowan Ellis"]
    assert linked(store, rowan.contact_id).source_record_id == "people/c1"
    assert store.get_sync_job(job.job_id).state["sync_token"]

    grace = fake.google_create({"names": [{"givenName": "Grace", "familyName": "Hopper"}], "emailAddresses": [{"value": "grace@example.com"}]})
    fake.google_edit("people/c1", organizations=[{"name": "Pagetek", "title": "Engineer"}])
    fake.requests.clear()
    sync_run, items = run(services, job)["import"]
    assert sync_run.config["full"] is False and {i.action for i in items} == {"created", "updated"}
    assert store.get(rowan.contact_id).organization.title == "Engineer"
    assert any("syncToken" in str(r) or r[1].endswith("connections") for r in fake.requests)

    fake.google_delete(grace["resourceName"])
    _, items = run(services, job)["import"]
    assert [i.action for i in items] == ["tombstoned"]
    assert store.get(items[0].contact_id).retention_state == "deleted" and not store.list_reviews("open")


def test_an_expired_sync_token_falls_back_to_a_full_listing(services, store, google):
    account, fake = google
    job = services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="import", config={"account_id": account.account_id}))
    run(services, job)
    fake.expire_tokens()
    fake.google_create({"names": [{"givenName": "Linus", "familyName": "Pauling"}]})
    sync_run, _ = run(services, job)["import"]
    assert sync_run.config["full"] is True and sync_run.status == "completed"
    assert {c.display_name for c in store.list()} >= {"Rowan Ellis", "Linus Pauling"}


# ---------------------------------------------------------------------- export and two-way


def test_weaver_contacts_are_created_with_groups_and_steady_state_is_quiet(app, services, store, google):
    account, fake = google
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com", tags="Work,Family"))
    job = two_way(services, account)
    out = run(services, job)
    assert [i.action for i in out["export"][1]] == ["create"]
    [person] = fake.find("Ada")
    groups = {g["name"]: r for r, g in fake.groups.items()}
    members = {m["contactGroupMembership"]["contactGroupResourceName"] for m in person["memberships"]}
    assert {"contactGroups/myContacts", groups["Work"], "contactGroups/family"} <= members  # Family is Google's system group
    assert linked(store, ada.contact_id).source_record_id == person["resourceName"]

    fake.requests.clear()
    out = run(services, job)
    assert writes(fake) == [] and out["export"][1] == []
    assert all(i.detail.get("reason") == "weaver_write" for i in out["import"][1])  # its own create, seen as an echo
    fake.stale_reads = 1  # Google's sync index lagging behind Weaver's write
    out = run(services, job)
    assert writes(fake) == [] and all(i.action == "skipped" or i.action == "unchanged" for i in out["import"][1])


def test_a_weaver_edit_sends_only_changed_fields_and_keeps_google_only_ones(app, services, store, google):
    account, fake = google
    job = two_way(services, account, all_contacts=True, tag=None)
    run(services, job)
    [rowan] = [c for c in store.list() if c.display_name == "Rowan Ellis"]
    edited = store.get(rowan.contact_id).model_dump(mode="json")
    edited["organization"] = {"company": "Pagetek", "title": "Engineer"}
    api_client(app).post("/contacts", json={"contact": edited})
    fake.requests.clear()
    run(services, job)
    [update] = [r for r in fake.requests if r[1].endswith(":updateContact")]
    assert update[0] == "PATCH"
    person = fake.people["people/c1"]
    assert person["organizations"] == [{"name": "Pagetek", "title": "Engineer"}]
    assert person["userDefined"] == ROWAN["userDefined"] and person["phoneNumbers"] == ROWAN["phoneNumbers"]


def test_an_etag_mismatch_merges_the_google_change_instead_of_overwriting(app, services, store, google):
    account, fake = google
    job = two_way(services, account, all_contacts=True, tag=None)
    run(services, job)
    [rowan] = [c for c in store.list() if c.display_name == "Rowan Ellis"]
    edited = store.get(rowan.contact_id).model_dump(mode="json")
    edited["nickname"] = "Rowie"
    api_client(app).post("/contacts", json={"contact": edited})
    export = services.sync_jobs.create_job(SyncJob(name="push", source_system="google_people", direction="export", config={"account_id": account.account_id, "all_contacts": True, "apply": True}))
    # Google changes between the plan and the write.
    just_before_writing(services, lambda: fake.google_edit("people/c1", organizations=[{"name": "Elsewhere"}]))
    _, items = run(services, export)["export"]
    assert [(i.action, i.status) for i in items] == [("update", "conflict")] and "nicknames" not in fake.people["people/c1"]
    assert store.get(rowan.contact_id).organization.company == "Elsewhere"  # Google's edit merged into Weaver
    run(services, export)
    person = fake.people["people/c1"]
    assert person["nicknames"] == [{"value": "Rowie"}] and person["organizations"] == [{"name": "Elsewhere"}]
    assert store.get(rowan.contact_id).organization.company == "Elsewhere"


def test_a_google_edit_reaches_outlook(app, services, store, google):
    account, fake = google
    ms_account, mailbox = microsoft_account(services)
    g = two_way(services, account, all_contacts=True, tag=None)
    m = services.sync_jobs.create_job(SyncJob(name="pagetek", source_system="microsoft_365", direction="two_way", config={"account_id": ms_account.account_id, "all_contacts": True, "apply": True}))
    run(services, g)
    run(services, m)
    fake.google_edit("people/c1", organizations=[{"name": "Pagetek", "title": "Director"}])
    run(services, g)
    run(services, m)
    assert mailbox.find(displayName="Rowan Ellis")[0]["jobTitle"] == "Director"


def test_photos_go_both_ways_without_looping(app, services, store, google):
    account, fake = google
    job = two_way(services, account, all_contacts=True, tag=None)
    fake.set_photo("people/c1", jpeg((200, 30, 30)))
    run(services, job)
    [rowan] = [c for c in store.list() if c.display_name == "Rowan Ellis"]
    assert store.get(rowan.contact_id).photos
    fake.requests.clear()
    run(services, job)
    assert writes(fake) == []

    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com", extra=f"PHOTO;ENCODING=b;TYPE=JPEG:{base64.b64encode(jpeg((10, 10, 200))).decode()}"))
    run(services, job)
    person = fake.people[linked(store, ada.contact_id).source_record_id]
    assert person["photos"] and any(r[1].endswith(":updateContactPhoto") for r in fake.requests)
    fake.requests.clear()
    run(services, job)
    run(services, job)
    assert writes(fake) == []


def test_untagging_a_contact_asks_before_deleting_its_google_copy(app, services, store, google):
    account, fake = google
    grace = import_vcard(services, vcard("w-grace", "Grace Hopper", email="grace@example.com"))
    job = two_way(services, account)
    run(services, job)
    resource = linked(store, grace.contact_id).source_record_id
    edited = store.get(grace.contact_id).model_dump(mode="json")
    edited["tags"] = []
    client = api_client(app)
    client.post("/contacts", json={"contact": edited})
    _, items = run(services, job)["export"]
    assert [i.action for i in items] == ["delete_needs_review"] and resource in fake.people
    [review] = [r for r in store.list_reviews("open") if r.review_type == "downstream_delete"]
    assert "Google" in review.reason
    client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"})
    run(services, job)
    assert resource not in fake.people and store.get(grace.contact_id).retention_state == "active"


def test_pending_preview_names_the_fields(app, services, store, google):
    account, fake = google
    job = two_way(services, account, all_contacts=True, tag=None)
    run(services, job)
    [rowan] = [c for c in store.list() if c.display_name == "Rowan Ellis"]
    edited = store.get(rowan.contact_id).model_dump(mode="json")
    edited["nickname"] = "Ro"
    api_client(app).post("/contacts", json={"contact": edited})
    pending = api_client(app).get("/admin/sync/pending").json()
    [entry] = [p for p in pending if p["job_id"] == job.job_id]
    [item] = entry["items"]
    assert item["action"] == "update" and item["fields"] == ["nicknames"]


def test_quota_429s_back_off_and_succeed(services, store, google):
    account, fake = google
    slept: list[float] = []
    services.google_sync.sleep = slept.append
    job = services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="import", config={"account_id": account.account_id}))
    fake.throttle(2)
    run(services, job)
    assert slept[:2] == [1.0, 1.0]
    assert [c.display_name for c in store.list()] == ["Rowan Ellis"]


def test_a_missing_account_fails_readably(services, store):
    job = services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="import", config={"account_id": "nope"}))
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "No Google account" in job_run.error_summary


# ---------------------------------------------------------------------- client (respx)


def test_client_maps_expired_tokens_and_etag_mismatches():
    with respx.mock(base_url="https://people.googleapis.com/v1") as mock:
        mock.get("/people/me/connections").mock(return_value=httpx.Response(400, json={"error": {"code": 400, "status": "FAILED_PRECONDITION", "message": "Sync token is expired. Clear local cache and retry call without the sync token."}}))
        mock.patch("/people/c1:updateContact").mock(return_value=httpx.Response(400, json={"error": {"code": 400, "status": "FAILED_PRECONDITION", "message": "Request person.etag is different than the current person.etag."}}))
        with PeopleClient(lambda _f: "t", sleep=lambda _s: None) as client:
            with pytest.raises(SyncTokenExpired):
                client.connections("old")
            with pytest.raises(EtagMismatch):
                client.update("people/c1", {"etag": "x"}, ["names"])


def test_client_refreshes_once_and_waits_after_a_write():
    tokens: list[bool] = []
    slept: list[float] = []
    clock = iter([0.0, 0.5, 10.0]).__next__
    with respx.mock(base_url="https://people.googleapis.com/v1") as mock:
        mock.post("/people:createContact").mock(side_effect=[httpx.Response(401), httpx.Response(200, json={"resourceName": "people/c9"})])
        mock.get("/people/c9").mock(return_value=httpx.Response(200, json={"resourceName": "people/c9"}))
        with PeopleClient(lambda force: tokens.append(force) or "t", sleep=slept.append, clock=clock, mutate_gap=2.0) as client:
            client.create({})
            client.get("people/c9")
    assert tokens == [False, True, False] and slept == [1.5]


# ---------------------------------------------------------------------- sign-in (respx)


def _id_token(**claims) -> str:
    encode = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{encode({'alg': 'none'})}.{encode(claims)}.sig"


@pytest.fixture
def google_configured(services):
    services.settings.google_client_id = "gclient.apps.googleusercontent.com"
    services.settings.google_client_secret = "gshh"
    yield services
    services.settings.google_client_id = None
    services.settings.google_client_secret = None


def test_connect_and_callback_store_an_encrypted_refresh_token(app, google_configured, store):
    services = google_configured
    admin = api_client(app)
    assert TestClient(app).get("/integrations/google/connect", follow_redirects=False).status_code == 401
    redirect = admin.get("/integrations/google/connect", follow_redirects=False)
    assert redirect.status_code == 303
    url = urlsplit(redirect.headers["location"])
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "accounts.google.com" and query["access_type"] == "offline" and "consent" in query["prompt"]
    assert "https://www.googleapis.com/auth/contacts" in query["scope"] and query["code_challenge_method"] == "S256"

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        assert challenge == query["code_challenge"] and form["client_secret"] == "gshh"
        return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3599, "scope": "openid email https://www.googleapis.com/auth/contacts", "id_token": _id_token(sub="g-42", email="ethan@gmail.example", name="Ethan")})

    with respx.mock as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(side_effect=token_endpoint)
        page = TestClient(app).get(f"/integrations/google/callback?code=c&state={query['state']}")
        assert page.status_code == 200 and "ethan@gmail.example is connected" in page.text
        assert "http-equiv=refresh" in page.text and "/console/integrations?connected=google&amp;account=" in page.text
        assert TestClient(app).get(f"/integrations/google/callback?code=c&state={query['state']}").status_code == 400
    [account] = [a for a in store.list_accounts() if a.provider == "google"]
    assert account.metadata["google_user_id"] == "g-42" and account.secret_value.startswith("enc:")
    assert services.auth.reveal_secret(account) == "rt-1"

    with respx.mock as mock:
        revoke = mock.post("https://oauth2.googleapis.com/revoke").mock(return_value=httpx.Response(200))
        out = admin.post(f"/integrations/google/accounts/{account.account_id}/disconnect")
    assert out.status_code == 200 and revoke.called and not services.auth.reveal_secret(store.get_account(account.account_id))


def test_a_consent_without_contacts_is_refused(app, google_configured):
    redirect = api_client(app).get("/integrations/google/connect", follow_redirects=False)
    state = parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]
    with respx.mock as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(return_value=httpx.Response(200, json={"access_token": "a", "refresh_token": "r", "scope": "openid email"}))
        page = TestClient(app).get(f"/integrations/google/callback?code=c&state={state}")
    assert page.status_code == 400 and "contacts" in page.text


def test_a_revoked_refresh_token_needs_reconnect(google_configured, store):
    services = google_configured
    account, _ = google_account(services)
    account = store.upsert_account(services.auth.protect_account(account.model_copy(update={"secret_value": "rt-1"})))
    with respx.mock as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(return_value=httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
        with pytest.raises(GoogleAuthError) as raised:
            services.google_auth.access_token(account)
    assert raised.value.reconnect and store.get_account(account.account_id).metadata["needs_reconnect"] is True


def test_connect_without_a_client_is_a_clear_503_and_fake_is_refused_in_production(app):
    response = api_client(app).get("/integrations/google/connect", follow_redirects=False)
    assert response.status_code == 503 and "WEAVER_GOOGLE_CLIENT_ID" in response.json()["detail"]
    with pytest.raises(ConfigurationError, match="WEAVER_GOOGLE_TRANSPORT"):
        validate_for_startup(Settings(environment="production", admin_password="a-strong-password-123", secret_key="s" * 40, google_transport="fake"))
