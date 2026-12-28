# Calendars and Dates

## Meetings as interactions

Two job types turn meetings with people you know into interactions (`kind: meeting`), so they show on timelines and count toward keep in touch:

- **Outlook** (`microsoft_calendar`): a mailbox connected with `?calendar=true`, which asks for `Calendars.Read`. See [Microsoft Sync](Microsoft-Sync.md).
- **Any calendar's ICS address** (`ics_calendar`): Google, iCloud, Nextcloud and Fastmail all offer a secret ICS link. The address is a secret, so it's stored encrypted on an `ics` account (`POST /admin/accounts` with `provider: "ics"`, a `username` label and the address as `secret_value`), and the job names that account. Repeating events are expanded, and each occurrence is its own interaction.

How it works:

- **Matching.** Attendee and organizer addresses are matched to contacts by email. Shared addresses never match, and your own addresses never do either: the mailbox, plus the job's `self_emails`.
- **What's kept.** Only meetings with at least one matched contact are kept, linked to every matched contact. Weaver stores the title, start, end and location, and leaves the body out unless the job sets `keep_body: true`.
- **What's skipped (defaults).** Meetings marked private or confidential (`skip_private`), all-day events (`skip_all_day`), and meetings with more than 25 attendees (`max_attendees`). Each run's result counts what was skipped and why.
- **Re-runs.** A re-run updates a meeting instead of logging it twice. Each run re-reads the last `resync_days` (14); the first run reads `past_days` (90). A meeting in that window that was cancelled, deleted or no longer matches anyone is removed. A summary you added to a synced meeting is kept.
- **Upcoming meetings** aren't logged until they've started, unless `future_days` is set.

## Dates and calendar feeds

- **Upcoming dates.** `GET /dates/upcoming?days=30` lists the birthdays, anniversaries and other dates of active contacts in the next `days` days (up to 366), soonest first, with the age being turned or the number of years when the year is known. Feb 29 falls on Feb 28 in other years. Dates in another calendar (Apple's Chinese or Hebrew birthdays) aren't converted: they're listed under `not_converted`. `today` and `tag` narrow it.
- **Calendar feeds.** `POST /admin/ics-feeds` (`label`, optional `tag`) issues a read-only ICS feed: one yearly all-day event per date, with stable UIDs, refreshed by the calendar app. Calendar apps can't send a password, so the feed's URL (`/feeds/wvr_ics_….ics`) is the secret: it's shown once, can be revoked (`DELETE /admin/ics-feeds/{id}`), and the route is rate limited. Other-calendar dates are left out.
