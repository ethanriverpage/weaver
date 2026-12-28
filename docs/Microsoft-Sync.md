# Microsoft 365 / Exchange sync

Weaver syncs contacts with one or more Exchange mailboxes over Microsoft Graph, using delegated permissions: each mailbox is signed in once, and Weaver keeps that mailbox's refresh token encrypted under `WEAVER_SECRET_KEY`.

## 1. Register the app in Entra (once)

1. Entra admin center → **App registrations** → **New registration**.
   - Name: `Weaver`.
   - Supported account types: **Accounts in any organizational directory (Multitenant)**. One registration then serves every work mailbox. A single-tenant registration works too; set `WEAVER_MS_TENANT` to that tenant's ID.
   - Redirect URI: platform **Web**, `https://<your Weaver host>/integrations/microsoft/callback`. It must match `WEAVER_BASE_URL` exactly.
2. **Certificates & secrets** → **New client secret**. Copy the value into `WEAVER_MS_CLIENT_SECRET`, and note the expiry: sign-in and refresh stop when it expires.
3. **API permissions** → **Add a permission** → Microsoft Graph → **Delegated**: `Contacts.ReadWrite`, `User.Read`, `offline_access`, `openid`, `profile`. For the Outlook calendar job (step 4) also add `Calendars.Read`.
4. In a tenant where users can't consent to apps themselves, an admin has to grant consent: **Enterprise applications** → Weaver → **Permissions** → **Grant admin consent**. That decision belongs to the tenant's admins.

Configure Weaver:

| Variable | Value |
|---|---|
| `WEAVER_MS_CLIENT_ID` | The registration's Application (client) ID |
| `WEAVER_MS_CLIENT_SECRET` | The client secret |
| `WEAVER_MS_TENANT` | `organizations` (default, any work account), a tenant ID or domain, or `consumers` |
| `WEAVER_BASE_URL` | The public HTTPS URL; the redirect URI is derived from it |

## 2. Connect a mailbox

While signed in to the console, open `https://<host>/integrations/microsoft/connect`. To force a specific tenant, use `?tenant=example.com`. After you sign in, Weaver takes you back to the console's Integrations page, where the mailbox is listed with an *Add a sync job* button. Each mailbox you connect becomes its own account; connecting the same mailbox again replaces its token.

- `POST /integrations/microsoft/accounts/{account_id}/disconnect` makes Weaver forget the token. Microsoft has no way to revoke a single refresh token. To cut access everywhere, remove Weaver's consent in the mailbox owner's account settings or in the tenant's Enterprise applications.
- If Microsoft refuses a refresh (expired, revoked, password reset), the account is marked `needs_reconnect` and its jobs fail until you connect it again. Repeated failures open one `sync_failure` review.

## 3. Create a sync job

```bash
curl -X POST https://<host>/admin/sync/jobs -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "name": "Work mailbox",
  "source_system": "microsoft_365",
  "direction": "two_way",
  "schedule_minutes": 15,
  "config": {"account_id": "<account_id>", "tag": "Work"}
}'
```

- `direction`: `import` (Outlook → Weaver), `export` (Weaver → Outlook) or `two_way` (import, then export).
- Export scope (required for `export` and `two_way`): `tag`, `address_book` (a tag-filtered CardDAV book), or `all_contacts: true`.
- `folder_id`: a contact folder ID. By default the job uses the mailbox's main Contacts folder.
- `apply`: `false` until the connection is turned on; don't set it by hand. A new job reads and writes nothing to Outlook. **Turn on…** on the Sync page shows once what would be added, updated and deleted there, and then turns it on (`POST /admin/sync/jobs/{id}/preview`, then `POST …/turn-on` with the preview's `plan_key`). From then on, changes and deletions sync by themselves; **Pause** stops both directions.
- `max_writes` (default 500): the most records one run writes; the rest wait for the next run.
- `max_change_percent` (default 25): the circuit breaker (below).

## 4. Meetings as interactions (calendar)

An Outlook calendar job turns meetings with people you know into interactions. It needs `Calendars.Read`, which Weaver asks for only when you connect with **`?calendar=true`**: `https://<host>/integrations/microsoft/connect?calendar=true`. A mailbox already connected for contacts keeps working as it is; connect it again with `calendar=true` to add the calendar. That's a new consent prompt, and in a tenant where users can't consent to apps, an admin has to grant `Calendars.Read` to the app first (Enterprise applications → Weaver → Permissions). Until then the calendar job fails with a message saying so, and contact sync is unaffected.

```bash
curl -X POST https://<host>/admin/sync/jobs -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "name": "Work calendar",
  "source_system": "microsoft_calendar",
  "schedule_minutes": 60,
  "config": {"account_id": "<account_id>"}
}'
```

- `calendar_id`: a calendar's ID. By default the job reads the mailbox's main calendar.
- What gets logged and the filters (`skip_private`, `skip_all_day`, `max_attendees`, `keep_body`, `past_days`, `resync_days`, `future_days`, `self_emails`): see [Calendars and Dates](Calendars.md#meetings-as-interactions).

## How it behaves

- **Incremental.** Imports use Graph delta queries, and the `deltaLink` is kept on the job. The first run reads everything. When Graph expires the token, the next run reads everything again, and contacts missing from that full read count as deleted.
- **No echoes.** After each write, Weaver stores the item's new `changeKey`, so the next import skips its own changes. Exchange sometimes gives a contact a new `changeKey` again later, with nothing in it changed; Weaver reads such a contact again but compares its content (photo included), so it doesn't count as a change.
- **Whole notes.** Graph's delta feed cuts notes off at 255 characters. Weaver reads any contact with notes that long on its own, so a shortened copy never replaces the full notes.
- **Two-way merge.** When a contact Weaver has written to is edited in Outlook, the edit is taken if Weaver hasn't changed that field since. If both sides changed it, Weaver opens one conflict review and doesn't push that contact until the conflict is resolved. Phones, emails, addresses and categories are added or removed one at a time, so an edit doesn't duplicate them.
- **Never a blind overwrite.** Every update is a `PATCH` with `If-Match`. If Outlook changed the item since Weaver read it (412), Weaver reads it again, merges the change as above, and pushes on the next run.
- **Duplicates wait.** A Weaver contact with an open merge review isn't created in Outlook until the review is decided, because the Outlook copy is usually the other side of that review.
- **Photos.** Weaver uploads the Exchange-safe photo (240 px, ≤ 10 KB JPEG) only when it changes, and imports photos changed in Outlook.
- **Deletes.** Deleting a contact in Weaver, or on any connected phone or address book, deletes it in Outlook on the next run, and deleting it in Outlook deletes it everywhere else. The extra copy left when two Outlook contacts are merged in Weaver goes too. Just before deleting, Weaver reads the item again and keeps any change it hadn't seen. Restoring the contact (History, Recently deleted, or Undo in the activity list) creates it in Outlook again. A contact that only left the scope (untagged) opens a `downstream_delete` review instead.
- **Circuit breaker.** If one run would change more than `max_change_percent` of the records linked to this mailbox (and at least 10), whether by importing Outlook edits and deletions or by pushing Weaver's, nothing is applied. The job pauses and a `sync_failure` review says how many records it would have changed. Resolving it with **Allow once and resume** (`chosen_action: allow_once`) lets the next run through; leaving it keeps the job paused. Updates and deletes that run plans but doesn't write, because they're over `max_writes`, stay allowed for later runs as long as they're planned exactly the same, so a large export can finish over several runs. What you saw in the preview when turning the connection on is allowed the same way. Any other change counts toward the limit as usual. A mailbox that was wiped or a bulk edit gone wrong can't spread to Weaver and from there to every other connector.
- **What happened.** The activity list on the Sync page (`GET /admin/sync/activity`) says what each sync added, updated and deleted, and undoes it.
- **Throttling.** 429, 503 and 504 responses are retried, honoring `Retry-After`.
- **Fields Graph can't hold** are written to a delimited block at the end of the Outlook notes; import strips it again.

## Local development

`WEAVER_GRAPH_TRANSPORT=fake` replaces Graph with an in-memory mailbox per account (`app/services/sync/graph_fake.py`). No app registration is needed. Create an account with `POST /admin/accounts` (`provider: microsoft`). Weaver refuses to start with the fake transport outside `local` and `test`.
