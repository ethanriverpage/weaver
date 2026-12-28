# Google Contacts sync

Weaver syncs contacts with one or more Google accounts over the People API, in both directions, on the same sync engine as Outlook and iCloud. Each account is signed in once with OAuth, and Weaver keeps its refresh token encrypted under `WEAVER_SECRET_KEY`.

## 1. Create the OAuth client (once)

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project (for example `weaver`) and enable the **People API** (APIs & Services → Library).
2. **OAuth consent screen**: User type **External**. Fill in the app name and your email, and add the scope `https://www.googleapis.com/auth/contacts`. Add your own Google accounts as test users.
3. **Publish the app** (OAuth consent screen → **Publish app** → *In production*). While it is in *Testing*, Google expires refresh tokens after 7 days, so sync would stop every week. An unverified app used only by its owner just shows a "Google hasn't verified this app" screen at sign-in; continue through it.
4. **Credentials** → **Create credentials** → **OAuth client ID**, type **Web application**. Authorized redirect URI: `https://<your Weaver host>/integrations/google/callback`. It must match `WEAVER_BASE_URL` exactly.

Configure Weaver:

| Variable | Value |
|---|---|
| `WEAVER_GOOGLE_CLIENT_ID` | The client ID (`….apps.googleusercontent.com`) |
| `WEAVER_GOOGLE_CLIENT_SECRET` | The client secret |
| `WEAVER_BASE_URL` | The public HTTPS URL; the redirect URI is derived from it |

## 2. Connect an account

On the console's **Integrations** page, choose **Connect a Google account** (or open `https://<host>/integrations/google/connect` while signed in). Tick the contacts permission on Google's consent screen; without it the connection is refused. Each Google account becomes its own Weaver account, and connecting the same account again replaces its token.

- **Disconnect** (or `POST /integrations/google/accounts/{account_id}/disconnect`) revokes Weaver's access at Google and forgets the token.
- If Google refuses a refresh (revoked, or expired because the app was left in *Testing*), the account is marked `needs_reconnect` and its jobs fail until you connect it again.

## 3. Create a sync job

On the **Sync** page choose **Google Contacts**, or:

```bash
curl -X POST https://<host>/admin/sync/jobs -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "name": "Gmail",
  "source_system": "google_people",
  "direction": "two_way",
  "schedule_minutes": 30,
  "config": {"account_id": "<account_id>", "tag": "Personal"}
}'
```

The config is the same as for Outlook and iCloud: an export needs a scope (`tag`, `address_book` or `all_contacts: true`), writes nothing until you turn it on (**Turn on…** on the Sync page shows what would change), and is limited by `max_writes` and `max_change_percent`.

## How it syncs

- **Pulling.** The first run lists every contact. Later runs send Google's sync token and get only what changed, deletions included. Google forgets a token after about 7 days without use; the next run then lists everyone again, and linked contacts that are gone count as deleted.
- **What maps.** Names (including phonetic), nickname, emails, phones, addresses, the first organization, birthday, anniversaries and dated events, relations, URLs, IM, notes (biography) and photos. Contact labels are tags: Google's *Starred*, *Family*, *Friends* and *Coworkers* map to those tags, other labels by name, and labels are created in Google when a tag needs one. *My Contacts* isn't a tag. User-defined fields and extra organizations are kept in Weaver as raw fields and never written back.
- **Writing.** Updates use the person's etag and name only the fields that changed, so anything Weaver doesn't model stays as it is in Google. If someone edited the contact in Google since Weaver read it, the etag check fails: Weaver merges Google's version first and pushes on the next run. Photos are sent with `updateContactPhoto`.
- **Deletes** go both ways by themselves once the connection is on, and are restorable in Weaver.
- **Quotas and lag.** Writes go one at a time, and a 429 waits as Google asks. Google's change index lags behind writes, so Weaver pauses briefly before reading after a write and treats a person still shown as it was before Weaver's write as an echo.
- **Duplicates with the phone.** If an iPhone also shows the Google account, contacts appear twice there. Use Weaver's CardDAV account on the phone instead.
