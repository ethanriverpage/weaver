"""Two-way Microsoft Graph sync.

Sync behaviour runs against FakeGraph (an in-memory mailbox speaking Graph's delta, ETag and
photo protocol). The Graph client, token refresh and the sign-in flow run against respx-mocked
Microsoft endpoints.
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

from app.schemas.contact import SyncJob
from app.services.microsoft_auth import MicrosoftAuthError
from app.services.sync.graph import GraphClient, PreconditionFailed
from app.services.sync.graph_fake import FakeGraph
from tests.helpers import api_client, import_vcard, just_before_writing, microsoft_account, turn_on


def vcard(uid: str, fn: str, *, email: str, tags: str = "Work", extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET;type=WORK:{email}", f"CATEGORIES:{tags}" if tags else "", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def jpeg(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (300, 300), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def two_way(services, account, **config) -> SyncJob:
    return services.sync_jobs.create_job(SyncJob(name="pagetek", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "tag": "Work", **config}))


def run(services, job: SyncJob) -> dict[str, tuple]:
    """Run the job; {direction: (sync_run, items)}."""
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


def writes(fake: FakeGraph) -> list[tuple[str, str]]:
    return [r for r in fake.requests if r[0] != "GET"]


@pytest.fixture
def mailbox(services):
    return microsoft_account(services, [{"displayName": "Rowan Ellis", "givenName": "Rowan", "surname": "Ellis", "emailAddresses": [{"address": "rowan@example.com"}], "categories": ["Work"]}], page_size=1)


# ---------------------------------------------------------------------- import via delta


def test_delta_import_is_incremental_and_handles_removals(services, store, mailbox):
    account, fake = mailbox
    job = services.sync_jobs.create_job(SyncJob(name="import", source_system="microsoft_365", config={"account_id": account.account_id}))
    fake.outlook_create({"displayName": "Avery Halloway", "emailAddresses": [{"address": "avery@example.com"}]})

    first = run(services, job)["import"]
    assert first[0].config["full"] and first[0].records_created == 2  # two pages of one
    assert store.get_sync_job(job.job_id).state["delta_link"].endswith("$deltatoken=2")

    second = run(services, job)["import"]
    assert (second[0].config["full"], second[0].records_seen) == (False, 0)

    [rowan] = fake.find(displayName="Rowan Ellis")
    fake.outlook_edit(rowan["id"], jobTitle="Cartographer")
    fake.outlook_delete(fake.find(displayName="Avery Halloway")[0]["id"])
    _, items = run(services, job)["import"]
    assert sorted(i.action for i in items) == ["tombstoned", "updated"]
    contact = store.get(store.find_contact_id_by_source("microsoft_365", rowan["id"]))
    assert contact.organization.title == "Cartographer"
    assert not store.list_reviews("open")
    assert store.count() == 1


def test_expired_delta_token_falls_back_to_a_full_sync(services, store, mailbox):
    account, fake = mailbox
    job = services.sync_jobs.create_job(SyncJob(name="import", source_system="microsoft_365", config={"account_id": account.account_id}))
    run(services, job)
    [rowan] = fake.find(displayName="Rowan Ellis")
    fake.contacts.pop(rowan["id"])  # gone without a trace in the delta history
    fake.changed_at.pop(rowan["id"])
    fake.expire_delta_tokens()
    sync_run, items = run(services, job)["import"]
    assert sync_run.config["delta_expired"] and [i.action for i in items] == ["tombstoned"]


# ---------------------------------------------------------------------- export, dry run, apply


def test_nothing_is_written_until_the_job_is_turned_on(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    import_vcard(services, vcard("solo", "Not Work", email="solo@example.com", tags=""))
    job = two_way(services, account)

    _, items = run(services, job)["export"]
    [create] = [i for i in items if i.action == "create"]
    assert create.contact_id == ada.contact_id and create.status == "planned"
    assert writes(fake) == [] and not fake.find(displayName="Ada Lovelace")

    turn_on(app, job)
    _, items = run(services, job)["export"]
    assert {i.action: i.status for i in items}["create"] == "applied"
    [graph_ada] = fake.find(displayName="Ada Lovelace")
    assert fake.extended[graph_ada["id"]][0]["value"] == ada.contact_id  # stable link
    assert graph_ada["emailAddresses"][0]["address"] == "ada@example.com"
    assert not fake.find(displayName="Not Work")  # out of scope


def test_steady_state_makes_no_writes_and_no_duplicates(services, store, mailbox):
    account, fake = mailbox
    import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)  # imports Rowan, creates Ada; Rowan is pushed back (now a mirror) with Weaver's id
    count = store.count()
    for _ in range(3):
        before = len(writes(fake))
        results = run(services, job)
        assert len(writes(fake)) == before, writes(fake)[before:]
        assert all(i.action == "unchanged" for i in results["import"][1])  # our own writes are skipped
    assert store.count() == count == 2 and len(fake.contacts) == 2


def test_edits_on_either_side_converge_in_one_cycle(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)
    [graph_ada] = fake.find(displayName="Ada Lovelace")

    # Outlook: a new phone and a job title. Weaver takes them without a conflict.
    fake.outlook_edit(graph_ada["id"], mobilePhone="+1 404 555 0100", jobTitle="Analyst")
    run(services, job)
    contact = store.get(ada.contact_id)
    assert contact.organization.title == "Analyst" and [p.value for p in contact.phones] == ["+1 404 555 0100"]
    assert [e.value for e in contact.emails] == ["ada@example.com"]  # no duplicated email
    assert not [c for c in contact.conflicts if c.status == "open"]

    # Weaver: a new company. Outlook gets it on the next run.
    edited = contact.model_dump(mode="json")
    edited["organization"]["company"] = "Analytical Engines"
    api_client(app).post("/contacts", json={"contact": edited})
    run(services, job)
    assert fake.get(graph_ada["id"])["companyName"] == "Analytical Engines"
    assert fake.get(graph_ada["id"])["jobTitle"] == "Analyst"  # a PATCH sends only what changed
    assert len(fake.contacts) == 2 and store.count() == 2


def test_a_conflicting_edit_opens_exactly_one_review(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)
    [graph_ada] = fake.find(displayName="Ada Lovelace")

    fake.outlook_edit(graph_ada["id"], jobTitle="Countess")
    edited = store.get(ada.contact_id).model_dump(mode="json")
    edited["organization"]["title"] = "Mathematician"
    api_client(app).post("/contacts", json={"contact": edited})
    for _ in range(3):
        results = run(services, job)
    reviews = [r for r in store.list_reviews("open") if r.review_type == "conflict"]
    assert len(reviews) == 1 and reviews[0].payload["values"] == ["Mathematician", "Countess"]
    assert store.get(ada.contact_id).organization.title == "Mathematician"
    assert fake.get(graph_ada["id"])["jobTitle"] == "Countess"  # never blindly overwritten
    assert [i.action for i in results["export"][1]] == ["blocked_by_conflict"]


def test_a_412_merges_the_outlook_change_instead_of_overwriting(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)
    [graph_ada] = fake.find(displayName="Ada Lovelace")

    edited = store.get(ada.contact_id).model_dump(mode="json") | {"nickname": "Ada"}
    api_client(app).post("/contacts", json={"contact": edited})
    # Someone edits in Outlook between the plan (with the old ETag) and the PATCH.
    just_before_writing(services, lambda: fake.outlook_edit(graph_ada["id"], department="Research"))
    _, items = run(services, job)["export"]
    assert [i.status for i in items if i.action == "update"] == ["conflict"]
    assert fake.get(graph_ada["id"]).get("nickName") is None and store.get(ada.contact_id).organization.department == "Research"

    run(services, job)
    assert fake.get(graph_ada["id"])["nickName"] == "Ada" and fake.get(graph_ada["id"])["department"] == "Research"


def test_a_contact_changed_since_the_plan_waits_for_the_next_run(services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    just_before_writing(services, lambda: store.upsert(store.get(ada.contact_id)))
    job = two_way(services, account, apply=True)
    _, items = run(services, job)["export"]
    assert [i.status for i in items if i.action == "create"] == ["stale"]
    assert not fake.find(displayName="Ada Lovelace")
    run(services, job)
    assert fake.find(displayName="Ada Lovelace")


def test_a_person_already_in_both_waits_for_the_merge_review(app, services, store, mailbox):
    account, fake = mailbox
    rowan = import_vcard(services, vcard("rowan", "Rowan Ellis", email="rowan@example.com"))  # also in Outlook
    job = two_way(services, account, apply=True)
    _, items = run(services, job)["export"]
    assert {i.contact_id: i.action for i in items}[rowan.contact_id] == "blocked_by_merge_review"
    assert len(fake.find(displayName="Rowan Ellis")) == 1

    [review] = [r for r in store.list_reviews("open") if r.review_type == "merge"]
    api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    run(services, job)
    run(services, job)
    assert len(fake.find(displayName="Rowan Ellis")) == 1 and len(fake.contacts) == 1
    assert len([c for c in store.list() if c.display_name == "Rowan Ellis"]) == 1


# ---------------------------------------------------------------------- photos


def test_photos_go_both_ways_without_looping(services, store, mailbox):
    account, fake = mailbox
    red = base64.b64encode(jpeg((200, 0, 0))).decode()
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com", extra=f"PHOTO;ENCODING=b;TYPE=JPEG:{red}"))
    job = two_way(services, account, apply=True)
    run(services, job)
    [graph_ada] = fake.find(displayName="Ada Lovelace")
    pushed = fake.photos[graph_ada["id"]]
    assert len(pushed) <= 10240 and Image.open(io.BytesIO(pushed)).size == (240, 240)  # the Exchange-safe derivative

    before = len(writes(fake))
    run(services, job)
    assert len(writes(fake)) == before  # no second upload

    blue = jpeg((0, 0, 200))
    fake.outlook_set_photo(graph_ada["id"], blue)
    run(services, job)
    contact = store.get(ada.contact_id)
    assert hashlib.sha256(base64.b64decode(contact.photos[0].value)).digest() == hashlib.sha256(blue).digest()
    before = len(writes(fake))
    run(services, job)
    assert len(writes(fake)) == before


# ---------------------------------------------------------------------- downstream deletes


def test_untagging_a_contact_asks_before_deleting_its_outlook_copy(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)
    [graph_ada] = fake.find(displayName="Ada Lovelace")

    contact = store.get(ada.contact_id)
    contact.tags = []
    store.upsert(contact)
    for _ in range(2):
        run(services, job)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "downstream_delete"]
    assert graph_ada["id"] in fake.contacts  # nothing deleted yet, and only one review

    api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"})
    _, items = run(services, job)["export"]
    assert [(i.action, i.status) for i in items] == [("delete", "applied")]
    assert graph_ada["id"] not in fake.contacts
    assert not any(r.source == "microsoft_365" for r in store.get(ada.contact_id).source_records)
    _, items = run(services, job)["import"]
    assert [i.action for i in items] == ["ignored"]  # the @removed for our own delete


def test_keeping_it_in_outlook_stops_asking(app, services, store, mailbox):
    account, fake = mailbox
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job = two_way(services, account, apply=True)
    run(services, job)
    contact = store.get(ada.contact_id)
    contact.tags = []
    store.upsert(contact)
    run(services, job)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "downstream_delete"]
    api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "keep"})
    _, items = run(services, job)["export"]
    assert items == [] and len(fake.contacts) == 2
    assert not [r for r in store.list_reviews("open") if r.review_type == "downstream_delete"]


def test_a_missing_account_fails_the_job_readably(services, store):
    job = services.sync_jobs.create_job(SyncJob(name="gone", source_system="microsoft_365", config={"account_id": "nope"}))
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "/integrations/microsoft/connect" in job_run.error_summary


# ---------------------------------------------------------------------- Graph client (respx)


def test_client_pages_retries_throttling_and_refreshes_once():
    sleeps: list[float] = []
    calls: list[bool] = []

    def token(force: bool) -> str:
        calls.append(force)
        return "new" if force else "old"

    with respx.mock(base_url="https://graph.microsoft.com/v1.0") as graph:
        graph.get("/me/contacts/delta", params={"$skiptoken": "a"}).mock(return_value=httpx.Response(200, json={"value": [{"id": "2"}], "@odata.deltaLink": "https://graph.microsoft.com/v1.0/me/contacts/delta?$deltatoken=z"}))
        graph.get("/me/contacts/delta").mock(side_effect=[
            httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken", "message": "expired"}}),
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(503),
            httpx.Response(200, json={"value": [{"id": "1"}], "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/contacts/delta?$skiptoken=a"}),
        ])
        with GraphClient(token, sleep=sleeps.append) as client:
            items, link = client.delta("/me/contacts/delta")
    assert [i["id"] for i in items] == ["1", "2"] and link.endswith("$deltatoken=z")
    assert sleeps == [7.0, 2.0]  # Retry-After honored, then backoff
    assert calls[:2] == [False, True]  # the 401 was retried once with a refreshed token


def test_client_maps_412_and_gives_up_after_max_retries():
    with respx.mock(base_url="https://graph.microsoft.com/v1.0") as graph:
        graph.patch("/me/contacts/x").mock(return_value=httpx.Response(412, json={"error": {"code": "ErrorIrresolvableConflict", "message": "changed"}}))
        graph.get("/me/contacts/y").mock(return_value=httpx.Response(429, headers={"Retry-After": "1"}))
        with GraphClient(lambda _f: "t", sleep=lambda _s: None, max_retries=2) as client:
            with pytest.raises(PreconditionFailed):
                client.request("PATCH", "/me/contacts/x", json={}, headers={"If-Match": 'W/"a"'})
            with pytest.raises(Exception, match="429"):
                client.get("/me/contacts/y")


# ---------------------------------------------------------------------- sign-in and tokens (respx)


def _id_token(**claims) -> str:
    encode = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{encode({'alg': 'none'})}.{encode(claims)}.sig"


@pytest.fixture
def ms_configured(services):
    services.settings.microsoft_client_id = "client-123"
    services.settings.microsoft_client_secret = "shh"
    yield services
    services.settings.microsoft_client_id = None
    services.settings.microsoft_client_secret = None


def test_connect_and_callback_store_an_encrypted_refresh_token(app, ms_configured, store):
    services = ms_configured
    admin = api_client(app)
    assert TestClient(app).get("/integrations/microsoft/connect", follow_redirects=False).status_code == 401
    redirect = admin.get("/integrations/microsoft/connect?tenant=northfield.example", follow_redirects=False)
    assert redirect.status_code == 303
    url = urlsplit(redirect.headers["location"])
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "login.microsoftonline.com" and url.path == "/northfield.example/oauth2/v2.0/authorize"
    assert query["code_challenge_method"] == "S256" and "Contacts.ReadWrite" in query["scope"] and "offline_access" in query["scope"]

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        assert challenge == query["code_challenge"] and form["code"] == "the-code" and form["client_secret"] == "shh"
        return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600, "id_token": _id_token(oid="user-1", tid="tenant-northfield", preferred_username="ethan@northfield.example", name="Ethan")})

    with respx.mock as mock:
        mock.post("https://login.microsoftonline.com/northfield.example/oauth2/v2.0/token").mock(side_effect=token_endpoint)
        services.microsoft_auth.transport = None
        page = TestClient(app).get(f"/integrations/microsoft/callback?code=the-code&state={query['state']}")
        assert page.status_code == 200 and "ethan@northfield.example is connected" in page.text
        again = TestClient(app).get(f"/integrations/microsoft/callback?code=the-code&state={query['state']}")
        assert again.status_code == 400 and "already used" in again.text  # single use

    [account] = [a for a in store.list_accounts() if a.provider == "microsoft"]
    assert account.username == "ethan@northfield.example" and account.metadata["ms_tenant_id"] == "tenant-northfield"
    assert account.secret_value.startswith("enc:") and "rt-1" not in account.secret_value
    assert services.auth.reveal_secret(account) == "rt-1"
    listed = admin.get("/admin/accounts").json()
    assert "rt-1" not in json.dumps(listed) and next(a for a in listed if a["account_id"] == account.account_id)["has_secret"]

    denied = TestClient(app).get("/integrations/microsoft/callback?error=access_denied&error_description=The+user+declined")
    assert denied.status_code == 400 and "access_denied" in denied.text
    assert "http-equiv=refresh" not in denied.text and "href='/console/integrations'" in denied.text  # stays, with a way back


def test_a_connected_mailbox_returns_to_the_console(app, ms_configured, store):
    redirect = api_client(app).get("/integrations/microsoft/connect", follow_redirects=False)
    state = parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]
    with respx.mock as mock:
        mock.post(url__regex=r"https://login\.microsoftonline\.com/.*/oauth2/v2\.0/token").mock(return_value=httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "id_token": _id_token(oid="u", tid="t", preferred_username="ethan@pagetek.example", name="Ethan")}))
        ms_configured.microsoft_auth.transport = None
        page = TestClient(app).get(f"/integrations/microsoft/callback?code=c&state={state}")
    [account] = [a for a in store.list_accounts() if a.provider == "microsoft"]
    # A same-origin meta refresh, not a 303: a redirect would carry on Microsoft's cross-site navigation and drop the SameSite=Strict session cookie.
    assert page.status_code == 200 and f"url=/console/integrations?connected=microsoft&amp;account={account.account_id}" in page.text


def test_refresh_rotates_tokens_and_a_revoked_grant_needs_reconnect(ms_configured, store):
    services = ms_configured
    account = store.upsert_account(services.auth.protect_account(services.store.get_account(microsoft_account(services)[0].account_id).model_copy(update={"secret_value": "rt-1", "metadata": {"authority": "organizations"}})))
    with respx.mock as mock:
        route = mock.post("https://login.microsoftonline.com/organizations/oauth2/v2.0/token")
        route.mock(return_value=httpx.Response(200, json={"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 3600}))
        assert services.microsoft_auth.access_token(account) == "at-2"
        assert services.microsoft_auth.access_token(account) == "at-2"  # cached
        assert route.call_count == 1
        assert services.auth.reveal_secret(store.get_account(account.account_id)) == "rt-2"

        route.mock(return_value=httpx.Response(400, json={"error": "invalid_grant", "error_description": "AADSTS700082: The refresh token has expired."}))
        with pytest.raises(MicrosoftAuthError) as raised:
            services.microsoft_auth.access_token(account, force=True)
    assert raised.value.reconnect and "invalid_grant" in str(raised.value)
    assert store.get_account(account.account_id).metadata["needs_reconnect"] is True


def test_connect_without_an_app_registration_is_a_clear_503(app):
    response = api_client(app).get("/integrations/microsoft/connect", follow_redirects=False)
    assert response.status_code == 503 and "WEAVER_MS_CLIENT_ID" in response.json()["detail"]


def test_fake_graph_is_refused_in_production():
    from app.core.config import ConfigurationError, Settings, validate_for_startup

    with pytest.raises(ConfigurationError, match="WEAVER_GRAPH_TRANSPORT"):
        validate_for_startup(Settings(environment="production", admin_password="a-strong-password-123", secret_key="s" * 40, graph_transport="fake"))
