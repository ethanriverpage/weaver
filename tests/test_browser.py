"""The console in a real browser: Playwright's bundled Chromium against a live server.

Opt in with `uv run pytest -m browser` after `npm run build` in frontend/ and
`uv run playwright install chromium` (CI does both). Every test gets a fresh database seeded by
scripts/seed_demo.py and its own server on a free port.
"""

from __future__ import annotations

import importlib.util
import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

import app.web as web

pytestmark = pytest.mark.browser
playwright_api = pytest.importorskip("playwright.sync_api")
expect = playwright_api.expect

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
PASSWORD = "test-admin-password"  # tests/conftest.py


def _seed_module():
    spec = importlib.util.spec_from_file_location("seed_demo", ROOT / "scripts" / "seed_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def browser() -> Iterator:
    if not (Path(web.FRONTEND_DIST) / "index.html").exists():
        pytest.skip("frontend not built; run `npm run build` in frontend/")
    with playwright_api.sync_playwright() as p:
        try:
            chromium = p.chromium.launch()
        except playwright_api.Error as exc:  # browsers not installed
            pytest.skip(f"Chromium unavailable ({str(exc).splitlines()[0]}); run `uv run playwright install chromium`")
        yield chromium
        chromium.close()


@pytest.fixture
def live(settings, services):
    """A seeded Weaver on a free port, served by a real uvicorn."""
    from app.main import create_app

    seeded = _seed_module().seed(services)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(settings, services), host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test server didn't start")
        time.sleep(0.02)
    yield {"url": f"http://127.0.0.1:{port}", **seeded}
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def page(browser, live):
    context = browser.new_context(base_url=live["url"], viewport={"width": 1440, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto("/console")
    page.get_by_label("Username").fill("admin")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="Overview", level=1)).to_be_visible()
    yield page
    context.close()
    assert errors == [], f"uncaught errors in the page: {errors}"


def nav(page, name: str):
    return page.get_by_role("navigation", name="Main").get_by_role("link", name=re.compile(rf"^{name}"))


def test_overview_counts_and_sign_out(page):
    conflicts = page.locator("section", has_text="Open conflicts")
    expect(conflicts.locator(".stat-value")).to_have_text("1")
    expect(page.get_by_role("link", name=re.compile(r"Reviews\s*4"))).to_be_visible()
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("form", name="Sign in")).to_be_visible()
    page.reload()  # the session cookie is really gone
    expect(page.get_by_role("form", name="Sign in")).to_be_visible()


def test_the_console_loads_its_fonts_and_everything_else_from_weaver(page, live):
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    for path in ("", "/contacts", f"/contacts/{live['avery_id']}", "/network", "/sync"):
        page.goto(f"/console{path}")
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        page.wait_for_load_state("networkidle")
    assert asked and [url for url in asked if not url.startswith((live["url"], "data:", "blob:"))] == []
    fonts = page.evaluate("""async () => {
      const wanted = ['600 16px "Barlow Condensed"', '700 16px "Barlow Condensed"', '400 16px "Source Serif 4 Variable"']
      return Promise.all(wanted.map(async (font) => (await document.fonts.load(font)).map((face) => face.status)))
    }""")
    assert all(faces and set(faces) == {"loaded"} for faces in fonts), fonts
    assert "SIL OPEN FONT LICENSE" in page.request.get("/console/licenses/barlow-condensed.txt").text()


def test_search_and_resolve_a_conflict_on_the_contact_page(page, live):
    nav(page, "Contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("kestrel")
    expect(page.get_by_role("link", name="Juno Okafor")).to_be_visible()
    expect(page.get_by_role("link", name="Rowan Ashby")).to_have_count(0)

    page.goto(f"/console/contacts/{live['avery_id']}")
    resolver = page.get_by_role("group", name="Title")
    resolver.get_by_role("button", name="Use Apple's").click()
    expect(page.get_by_role("status").filter(has_text="Title set to “Head of Surveys”")).to_be_visible()
    expect(resolver).to_have_count(0)
    expect(page.get_by_text("Head of Surveys · Lantern & Finch Cartography")).to_be_visible()

    expect(page.locator(".data-list > div", has=page.locator("dt", has_text="Title"))).to_contain_text("Head of Surveys")


def test_edit_a_phone_and_add_an_email_on_the_contact_page(page, live):
    page.goto(f"/console/contacts/{live['avery_id']}")
    page.get_by_role("button", name="Edit contact").click()
    form = page.get_by_role("form", name="Edit contact")
    form.get_by_role("listitem", name="phone 2").get_by_label("Phone", exact=True).fill("+1 404 555 0123")
    form.get_by_role("button", name="Add email").click()
    new_row = form.get_by_role("group", name="Emails").get_by_role("listitem").last
    expect(new_row.get_by_label("Email", exact=True)).to_be_focused()
    new_row.get_by_label("Email", exact=True).fill("avery@new.example")
    new_row.get_by_label("Label", exact=True).fill("work")
    # An address part the form shows apart (the suite) survives an edit of another part.
    form.get_by_role("listitem", name="address 2").get_by_label("City", exact=True).fill("Marietta")
    expect(form.get_by_role("button", name="Save")).to_be_in_viewport()  # it stays in reach
    form.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status").filter(has_text="Contact saved")).to_be_visible()
    expect(form).to_have_count(0)
    row = lambda label: page.locator(".data-list > div", has=page.locator("dt", has_text=label))  # noqa: E731
    expect(row("Phones")).to_contain_text("(404) 555-0123")
    expect(row("Phones")).not_to_contain_text("(404) 555-0199")
    expect(row("Emails")).to_contain_text("avery@new.example")
    expect(row("Addresses")).to_contain_text("Suite 400, 200 Meridian Plaza, Marietta, GA")

    page.reload()  # it was saved, not just shown
    expect(page.locator(".data-list > div", has=page.locator("dt", has_text="Emails"))).to_contain_text("avery@new.example")


def test_the_contact_list_shows_photos_and_initials(page, live):
    page.goto("/console/contacts")
    photo = page.locator(f'tr:has(a[href$="/contacts/{live["avery_id"]}"]) .avatar img')
    expect(photo).to_be_visible()
    assert photo.evaluate("img => img.decode().then(() => img.naturalWidth)") > 0
    expect(page.get_by_role("row").filter(has_text="Rowan Ashby").locator(".avatar")).to_have_text("RA")
    expect(page.get_by_role("row").filter(has_text="Dr. Avery Quinn Halloway PhD").locator(".avatar")).to_have_text("AH")


def test_delete_a_contact_then_restore_it_from_the_trash(page, live):
    page.goto(f"/console/contacts/{live['avery_id']}")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Delete").click()
    expect(page.get_by_text("This contact is deleted")).to_be_visible()

    nav(page, "Contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("avery")
    expect(page.get_by_role("link", name="Avery Quinn Halloway", exact=True)).to_have_count(0)
    page.get_by_role("link", name="Recently deleted").click()
    trash = page.get_by_role("table", name="Deleted contacts")
    trash.get_by_role("row", name=re.compile(r"^Avery Quinn Halloway\b")).get_by_role("button", name="Restore").click()
    expect(page.get_by_role("status").filter(has_text="restored")).to_be_visible()
    expect(page.get_by_text("Nothing is deleted")).to_be_visible()
    page.get_by_role("link", name="All contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("avery")
    expect(page.get_by_role("link", name="Avery Quinn Halloway", exact=True)).to_be_visible()


def test_put_back_an_earlier_version_from_the_history(page, live):
    page.goto(f"/console/contacts/{live['avery_id']}")
    page.get_by_role("button", name="Edit contact").click()
    form = page.get_by_role("form", name="Edit contact")
    work = form.get_by_role("group", name="Work")
    title = work.get_by_label("Title").input_value()
    work.get_by_label("Title").fill("Lighthouse keeper")
    form.get_by_role("button", name="Save").click()
    history = page.locator("section", has=page.get_by_role("heading", name="History", exact=True))
    expect(history.locator("li").first).to_contain_text("Lighthouse keeper")
    page.once("dialog", lambda dialog: dialog.accept())
    history.get_by_role("button", name=re.compile("^Restore the version of")).first.click()
    expect(page.get_by_role("status").filter(has_text="Restored")).to_be_visible()
    expect(history.locator("li").first).to_contain_text("Earlier version restored")
    expect(history.locator("li").first).to_contain_text(title)


def test_add_a_new_contact(page):
    nav(page, "Contacts").click()
    page.get_by_role("link", name="New contact").click()
    form = page.get_by_role("form", name="New contact")
    form.get_by_label("First name").fill("Marisol")
    form.get_by_label("Last name").fill("Quintero")
    form.get_by_label("Email").fill("marisol@example.com")
    form.get_by_role("button", name="Add contact").click()
    expect(page.get_by_role("heading", name="Marisol Quintero", level=1)).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="Marisol Quintero added")).to_be_visible()


def test_merge_review_then_undo(page):
    nav(page, "Reviews").click()
    page.get_by_role("button", name=re.compile("Possible duplicates")).click()
    first = page.locator("section.panel").filter(has=page.get_by_role("table", name="Compare contacts")).first
    expect(first.locator(".shared").first).to_be_visible()
    first.get_by_role("button", name=re.compile(r"^Merge \d contacts$")).click()
    toast = page.get_by_role("status").filter(has_text="Merged")
    expect(toast).to_be_visible()
    expect(toast.get_by_role("button", name="Undo")).to_be_visible()

    page.get_by_label("Review state").select_option("resolved")
    merged = page.locator("section.panel").filter(has_text="Possible duplicate").filter(has=page.get_by_role("button", name="Undo merge")).first
    merged.get_by_role("button", name="Undo merge").click()
    expect(page.get_by_role("status").filter(has_text="Unmerged")).to_be_visible()


def test_import_a_vcard_file(page):
    nav(page, "Import").click()
    page.get_by_test_id("import-file").set_input_files(str(FIXTURES / "apple" / "avery-halloway.vcf"))
    report = page.get_by_role("list", name="Import results")
    expect(report.get_by_role("listitem")).to_have_count(1)
    expect(page.locator(".stat-card", has_text="Unchanged").locator(".stat-value")).to_have_text(re.compile(r"[01]"))


def test_turn_on_a_connection_and_undo_a_sync(page):
    nav(page, "Sync").click()
    row = page.get_by_role("row", name=re.compile("Work contacts to Outlook"))
    row.get_by_role("button", name="Turn on").click()
    dialog = page.get_by_role("dialog", name="Turn on Work contacts to Outlook")
    expect(dialog.locator("summary")).to_contain_text("added to Outlook")
    dialog.get_by_role("button", name="Turn on", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(row).to_contain_text("On")
    row.get_by_role("button", name="Sync now").click()
    expect(page.get_by_role("button", name=re.compile(r"Outlook: 1 added"))).to_be_visible()

    # Undo what a sync brought in: the contact goes, and is restorable.
    page.get_by_role("button", name=re.compile(r"Weaver: \d+ added")).last.click()
    changes = page.get_by_role("list", name="Changes")
    undo = changes.get_by_role("button", name=re.compile("^Undo: .* added")).first
    name = re.match("Undo: (.*) added", undo.get_attribute("aria-label")).group(1)
    undo.click()
    expect(page.get_by_role("status").filter(has_text="1 undone")).to_be_visible()
    page.goto("/console/contacts?view=trash")
    expect(page.get_by_role("link", name=name)).to_be_visible()


def test_pause_and_edit_a_job(page):
    nav(page, "Sync").click()
    row = page.get_by_role("row", name=re.compile("Work Outlook"))
    row.get_by_role("button", name="Pause").click()
    expect(row).to_contain_text("Paused")
    row.get_by_role("button", name="Edit").click()
    dialog = page.get_by_role("dialog", name=re.compile("Edit Work Outlook"))
    dialog.get_by_label("Every (minutes)").fill("15")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_have_count(0)
    row.get_by_role("button", name="Resume").click()
    expect(row).to_contain_text("every 15 min")


def test_device_password_is_shown_once_and_revocable(page):
    nav(page, "Access").click()
    page.get_by_label("Device name").fill("Test iPad")
    page.get_by_role("button", name="Add device").click()
    secret = page.get_by_role("region", name="Password for Test iPad")
    expect(secret.locator(".secret-value")).to_have_text(re.compile(r"^[a-z0-9]{4}(-[a-z0-9]{4}){4}$"))
    secret.get_by_role("button", name="I've saved it").click()
    expect(secret).to_have_count(0)
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("row", name=re.compile("Test iPad")).get_by_role("button", name="Revoke").click()
    expect(page.get_by_role("row", name=re.compile("Test iPad"))).to_have_count(0)


def test_a_webhook_secret_is_shown_once_and_it_can_be_turned_off(page):
    nav(page, "Access").click()
    form = page.get_by_role("form", name="Add a webhook")
    form.get_by_label("Name").fill("Test hook")
    form.get_by_label("URL").fill("https://93.184.216.34/weaver")  # a public address; nothing is sent
    form.get_by_role("button", name="Add webhook").click()
    secret = page.get_by_role("region", name="Signing secret for Test hook")
    expect(secret.locator(".secret-value")).to_have_text(re.compile(r"^whsec_"))
    secret.get_by_role("button", name="I've saved it").click()
    hook = page.get_by_role("list", name="Webhooks").get_by_role("listitem").filter(has_text="Test hook")
    hook.get_by_role("button", name="Turn off").click()
    expect(hook).to_contain_text("off")
    # A private address is refused (no WEAVER_WEBHOOK_ALLOWLIST here).
    form.get_by_label("Name").fill("LAN hook")
    form.get_by_label("URL").fill("http://192.168.1.10/hook")
    form.get_by_role("button", name="Add webhook").click()
    expect(page.get_by_role("alert").or_(page.get_by_role("status")).filter(has_text="private or local")).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    hook.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("list", name="Webhooks")).to_have_count(0)


def test_a_synced_meeting_shows_on_the_timeline_with_its_calendar(page):
    nav(page, "Sync").click()
    row = page.get_by_role("row", name=re.compile("Work calendar"))
    expect(row).to_contain_text("Outlook calendar")
    row.get_by_role("button", name="Edit").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Skip private meetings")).to_be_checked()
    dialog.get_by_role("button", name="Cancel").click()
    nav(page, "Contacts").click()
    page.get_by_role("link", name="Mara Lindqvist").first.click()
    expect(page.get_by_text("Calibration planning")).to_be_visible()
    expect(page.get_by_text(re.compile(r"logged by Work calendar calendar"))).to_be_visible()
    expect(page.get_by_text("Vendor call")).to_have_count(0)


def test_archive_a_contact_and_mark_yourself(page):
    nav(page, "Contacts").click()
    page.get_by_role("link", name="Mara Lindqvist").first.click()
    page.get_by_role("button", name="Archive", exact=True).click()
    expect(page.get_by_role("note").filter(has_text="Archived")).to_be_visible()
    nav(page, "Contacts").click()
    expect(page.get_by_role("link", name="Mara Lindqvist")).to_have_count(0)
    page.get_by_role("link", name="Archived").click()
    page.get_by_role("link", name="Mara Lindqvist").click()
    page.get_by_role("button", name="Unarchive").click()
    expect(page.get_by_role("button", name="Archive", exact=True)).to_be_visible()
    page.get_by_role("button", name="This is me").click()
    you = page.get_by_role("note").filter(has_text="Not me")
    expect(you).to_be_visible()
    you.get_by_role("button", name="Not me").click()
    expect(you).to_have_count(0)


def test_the_full_export_downloads_from_access(page, live):
    nav(page, "Access").click()
    panel = page.locator("section.panel", has=page.get_by_role("heading", name="Backups and export"))
    expect(panel).to_contain_text("No backup folder")
    with page.expect_download() as download:
        panel.get_by_role("link", name="Download everything (JSON)").click()
    data = json.loads(open(download.value.path(), encoding="utf-8").read())
    assert data["format"] == "weaver-export" and any(c["display_name"] == "Juno Okafor" for c in data["contacts"])


def test_birthdays_view_and_a_calendar_feed(page, live):
    nav(page, "Contacts").click()
    page.get_by_role("link", name="Birthdays").click()
    november = page.get_by_role("list", name=re.compile(r"Birthdays in \d{4}-11"))
    expect(november).to_contain_text("Avery Quinn Halloway")
    expect(page.locator("section.panel", has_text="In another calendar")).to_contain_text("chinese calendar")

    nav(page, "Access").click()
    page.get_by_label("Feed name").fill("Test calendar")
    page.get_by_role("button", name="Add feed").click()
    secret = page.get_by_role("region", name="Feed address for Test calendar")
    url = secret.locator(".secret-value").inner_text()
    assert re.search(r"/feeds/wvr_ics_[^/]+\.ics$", url)
    feed = page.request.get(live["url"] + "/" + url.split("/", 3)[3])  # no session needed: the URL is the secret
    assert feed.status == 200 and "BEGIN:VCALENDAR" in feed.text() and "Avery Quinn Halloway's birthday" in feed.text()
    secret.get_by_role("button", name="I've saved it").click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("table", name="Calendar feeds").get_by_role("row", name=re.compile("Test calendar")).get_by_role("button", name="Stop").click()
    expect(page.get_by_role("table", name="Calendar feeds")).to_have_count(0)
    assert page.request.get(live["url"] + "/" + url.split("/", 3)[3]).status == 404


def test_log_a_group_interaction_and_a_note_on_the_timeline(page, live):
    page.goto(f"/console/contacts/{live['avery_id']}")
    timeline = page.get_by_role("region", name="Timeline")
    expect(timeline).to_contain_text("Caught up about the kitchen remodel.")  # seeded
    expect(timeline).to_contain_text("old river channels")

    timeline.get_by_role("button", name="Log interaction").click()
    form = timeline.get_by_role("form", name="Log an interaction")
    form.get_by_label("Kind").select_option("activity")
    form.get_by_label("Title").fill("Survey walk")
    form.get_by_label("What happened").fill("Walked the levee with the new GPS rig.")
    form.get_by_role("searchbox", name="Also with").fill("rowan")
    form.get_by_role("button", name="Add Rowan Ashby").click()
    form.get_by_role("button", name="Log it").click()
    expect(page.get_by_role("status").filter(has_text="Interaction logged")).to_be_visible()
    walk = timeline.get_by_role("article", name="Activity: Survey walk")
    expect(walk).to_contain_text("Rowan Ashby")

    timeline.get_by_role("button", name="Add note").click()
    note = timeline.get_by_role("form", name="Add a note")
    note.get_by_label("Note").fill("Prefers the early tide tables.")
    note.get_by_role("button", name="Add note").click()
    expect(note).to_have_count(0)  # saved: until then, leaving asks first
    expect(timeline).to_contain_text("Prefers the early tide tables.")

    # The group activity is on Rowan's page too, and search finds people by what was logged.
    walk.get_by_role("link", name="Rowan Ashby").click()
    expect(page.get_by_role("region", name="Timeline").get_by_role("article", name="Activity: Survey walk")).to_be_visible()
    nav(page, "Contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("levee")
    expect(page.get_by_role("link", name="Rowan Ashby")).to_be_visible()
    expect(page.get_by_role("link", name="Avery Quinn Halloway", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Juno Okafor")).to_have_count(0)
    page.get_by_role("searchbox", name="Search contacts").fill("")
    page.get_by_label("Sort by").select_option("recent")
    first = page.get_by_role("table").locator("tbody tr").first
    expect(first).to_contain_text(re.compile("Avery Quinn Halloway|Rowan Ashby"))


def test_the_journal_page(page):
    nav(page, "Journal").click()
    entries = page.get_by_role("list", name="Journal entries")
    expect(entries).to_contain_text("Plan a dinner for the cartography crowd")
    expect(entries).to_contain_text("old river channels")
    page.get_by_label("About").select_option("general")
    expect(entries).not_to_contain_text("old river channels")
    page.get_by_label("About").select_option("all")
    page.get_by_role("searchbox", name="Search the journal").fill("avery")  # a linked contact's name
    expect(entries).to_contain_text("old river channels")
    expect(entries).not_to_contain_text("Plan a dinner")

    page.get_by_role("button", name="New entry").click()
    form = page.get_by_role("form", name="Add a note")
    form.get_by_label("Note").fill("Avery's survey results are due in March.")
    form.get_by_role("button", name="Add note").click()
    expect(entries).to_contain_text("survey results are due in March")
    entry = entries.get_by_role("listitem").filter(has_text="survey results")
    page.once("dialog", lambda dialog: dialog.accept())
    entry.get_by_role("button", name="Delete note").click()
    expect(entries).not_to_contain_text("survey results are due in March")


def test_due_panel_reminders_and_keep_in_touch(page, live):
    due = page.locator("section.panel", has=page.get_by_role("heading", name="Due"))
    expect(due).to_contain_text("Send Juno the survey photos")
    expect(due.get_by_role("list", name="Overdue to be in touch")).to_contain_text("Juno Okafor")
    due.get_by_role("button", name="Done: Send Juno the survey photos").click()
    expect(page.get_by_role("status").filter(has_text="Done: Send Juno the survey photos")).to_be_visible()
    expect(due).not_to_contain_text("Send Juno the survey photos")

    # A contact's reminders and keep in touch; logging an interaction clears the overdue.
    due.get_by_role("link", name="Juno Okafor").click()
    reminders = page.get_by_role("region", name="Reminders")
    expect(reminders).to_contain_text("Overdue by")
    reminders.get_by_role("button", name="Add reminder").click()
    form = reminders.get_by_role("form", name="Add a reminder")
    form.get_by_label("Remind me to").fill("Ask about the spring field visit")
    form.get_by_label("Repeat").select_option("quarterly")
    form.get_by_role("button", name="Add reminder").click()
    expect(reminders.get_by_role("article", name="Reminder: Ask about the spring field visit")).to_contain_text("Every 3 months")
    reminders.get_by_label("Snooze Ask about the spring field visit").select_option("week")
    expect(page.get_by_role("status").filter(has_text="Snoozed until")).to_be_visible()

    timeline = page.get_by_role("region", name="Timeline")
    timeline.get_by_role("button", name="Log interaction").click()
    timeline.get_by_label("What happened").fill("Quick call.")
    timeline.get_by_role("button", name="Log it").click()
    expect(reminders).to_contain_text("Next by")

    nav(page, "Reminders").click()
    expect(page.get_by_role("list", name="Open reminders")).to_contain_text("Back up the field notebooks")
    expect(page.get_by_role("list", name="Overdue to be in touch")).to_have_count(0)
    page.get_by_role("link", name="Completed").click()
    expect(page.get_by_role("list", name="Completed reminders")).to_contain_text("Send Juno the survey photos")


def test_a_pinned_theme_survives_a_reload(page):
    background = "getComputedStyle(document.body).backgroundColor"
    page.get_by_role("combobox", name="Theme").select_option("dark")  # Playwright's browser prefers light
    dark = page.evaluate(background)
    page.get_by_role("combobox", name="Theme").select_option("light")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    light = page.evaluate(background)
    assert light != dark
    page.reload()
    expect(page.get_by_role("combobox", name="Theme")).to_have_value("light")
    assert page.evaluate("document.documentElement.dataset.theme") == "light" and page.evaluate(background) == light
    page.get_by_role("combobox", name="Theme").select_option("system")
    expect(page.locator("html")).not_to_have_attribute("data-theme", "light")


def test_profile_fields_end_a_job_and_deceased(page, live):
    nav(page, "Contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("KX4TDW")  # a custom field's value
    page.get_by_role("link", name="Rowan Ashby").click()
    details = page.locator("section.panel", has=page.get_by_role("heading", name="Details"))
    expect(details).to_contain_text("Tide-gauge workshop in Savannah, 2021")
    expect(details).to_contain_text("Callsign KX4TDW")
    expect(details).to_contain_text("Hydrographer, Harbor Survey Co")

    details.get_by_role("button", name="Edit contact").click()
    form = details.get_by_role("form", name="Edit contact")
    form.get_by_role("button", name="Ended this job").click()
    form.get_by_role("group", name="Past jobs").get_by_role("listitem").last.get_by_label("To", exact=True).fill("2026-11")
    form.get_by_label("Deceased", exact=True).check()
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    expect(details).to_contain_text("Tidewater Instruments")
    expect(details).to_contain_text("…–2026-11")
    expect(page.get_by_role("note")).to_contain_text("Deceased")

    nav(page, "Contacts").click()
    page.get_by_role("searchbox", name="Search contacts").fill("Rowan")
    expect(page.get_by_role("row", name=re.compile("Rowan Ashby"))).to_contain_text("deceased")


def test_relationships_and_the_network(page, live):
    nav(page, "Network").click()
    graph = page.get_by_role("img", name="Network graph")
    expect(graph.get_by_role("link", name="Juno Okafor")).to_be_visible()
    expect(graph.locator("line.edge.relationship")).to_have_count(1)
    graph.get_by_role("link", name="Juno Okafor").click()
    relationships = page.get_by_role("region", name="Relationships")
    expect(relationships.get_by_role("link", name="Rowan Ashby")).to_be_visible()
    relationships.get_by_role("link", name="Rowan Ashby").click()
    expect(page.get_by_role("list", name="Linked from other cards")).to_contain_text("Juno Okafor colleague")

    # Add one from the picker: Rowan's card gains Juno as a friend, linked.
    relationships = page.get_by_role("region", name="Relationships")
    relationships.get_by_role("button", name="Add relationship").click()
    form = relationships.get_by_role("form", name="Add a relationship")
    form.get_by_role("searchbox", name="Person").fill("Juno")
    form.get_by_role("button", name="Add Juno Okafor").click()
    form.get_by_label("They are this contact's…").fill("friend")
    form.get_by_role("button", name="Add relationship").click()
    expect(page.get_by_role("status").filter(has_text="Relationship added")).to_be_visible()
    expect(relationships.get_by_role("list", name="On this card")).to_contain_text("Juno Okafor friend")


def test_narrow_screens_do_not_scroll_sideways(page, live):
    page.set_viewport_size({"width": 375, "height": 812})
    for path in ("/console", "/console/contacts", "/console/contacts/new", "/console/contacts?view=trash", "/console/contacts?view=birthdays", "/console/journal", "/console/reminders", "/console/network", f"/console/contacts/{live['avery_id']}", "/console/reviews", "/console/sync", "/console/integrations", "/console/import", "/console/access"):
        page.goto(path)
        page.wait_for_load_state("networkidle")
        assert page.evaluate("document.documentElement.scrollWidth") <= 375, path
        for button in page.locator(".help-button:visible").all():
            button.focus()
            tip = page.get_by_role("tooltip").bounding_box()
            assert tip["x"] >= 0 and tip["x"] + tip["width"] <= 375, (path, button.get_attribute("aria-label"))
            assert page.evaluate("document.documentElement.scrollWidth") <= 375, (path, button.get_attribute("aria-label"))
