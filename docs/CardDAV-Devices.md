# Contacts on your devices (CardDAV)

Weaver serves your contacts over CardDAV (RFC 6352, with RFC 6578 sync, so devices fetch only what changed). Each device is **read-only** unless you let it edit: then edits, new contacts and deletions made on it flow into Weaver and from there to every connected system (see *Editing on a device*).

Devices need HTTPS ([Deployment](Deployment.md)).

## 1. Issue a password for the device

Each device gets its own app password, so you can revoke one without touching the others:

```bash
curl -X POST https://weaver.example.com/admin/app-passwords \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"label": "My iPhone"}'
```

Add `"carddav_write": true` to let the device edit (or tick *Can edit contacts* under Access in the console; `PATCH /admin/app-passwords/{id}` with `{"carddav_write": true}` changes it later). The response shows the password once (`xxxx-xxxx-xxxx-xxxx-xxxx`). The username is your Weaver username (`WEAVER_ADMIN_USERNAME`). App passwords only open CardDAV, never the API or the console. `DELETE /admin/app-passwords/{credential_id}` revokes one, and `GET /admin/app-passwords` shows when each was last used.

## 2. Add the account

**iPhone / iPad:** Settings → Apps → Contacts → Contacts Accounts → Add Account → Other → Add CardDAV Account.
- Server: `weaver.example.com` (the hostname only; iOS finds `/.well-known/carddav` itself)
- User name: your Weaver username
- Password: the app password

Turn on Contacts for the account. The address books appear as a separate group in the Contacts app ("Weaver Contacts", plus any tag books).

**Mac:** Contacts → Settings → Accounts → + → Other Contacts Account → CardDAV, Account Type "Manual", Server Address `weaver.example.com`.

**Android (DAVx5):** Add account → "Login with URL and user name", Base URL `https://weaver.example.com/carddav/`.

**Thunderbird:** Address Book → New Address Book → Add CardDAV Address Book, URL `https://weaver.example.com/carddav/`.

**vdirsyncer** (or another script): a `carddav` storage with `url = "https://weaver.example.com/"` and `read_only = true`.

## Which vCard a device gets

Apple devices (iOS `dataaccessd`, macOS Contacts) get **vCard 3.0 in Apple's dialect**: custom labels, birthdays without a year, phonetic names and photos come through as Apple wrote them. Every other client gets **vCard 4.0**.

Weaver chooses from the User-Agent. To pin a device, set `carddav_profile` (`apple` or `generic`) when you create its app password, or later with `PATCH /admin/app-passwords/{credential_id}` (`null` to detect again).

## Tag-filtered address books

Every active contact is in the built-in `contacts` book. To give a device a smaller book as well, add one per tag:

```bash
curl -X PUT https://weaver.example.com/admin/address-books/work \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"book_id": "work", "display_name": "Work", "tag": "work"}'
```

Tags match without regard to case. When a contact loses the tag, it disappears from that book on the next sync. `GET /admin/address-books` lists the books and `DELETE /admin/address-books/{id}` removes one.

## What devices see

- Merged contacts appear once, as the merged contact. Deleted contacts disappear.
- A change in Weaver reaches a device on its next sync. iOS polls on its own schedule, or immediately when you pull down in the Contacts list.
- Interactions and journal entries (including notes an agent adds with `add_note`) are never sent to devices. The card's own notes, edited in the console or with `update_contact`, are.

## Editing on a device

Only devices whose password allows it can write; the others get `403` and see read-only privileges, so their Contacts app doesn't offer to edit.

- **Edits** are merged, not overwritten. The device sends the ETag of the card it read (`If-Match`); if the contact changed in Weaver since, the device gets `412`, reads it again and retries. What the device changed is taken, field by field and item by item, and recorded as coming from that device (`carddav_client:<id>`, shown as *Device* on provenance chips). Weaver reformats the card, so it returns no ETag and the device reads the card back.
- **New contacts** are created where the device put them. A new card that shares an email or phone with someone opens a merge review, like any import. A card added to a tag-filtered book gets that tag.
- **Deletions** are real: the contact is deleted in Weaver, so it leaves every device, and the connections that are on delete it from Outlook, iCloud and Google. It stays in Recently deleted; restoring it brings it back everywhere.
- **Everywhere else.** An edit from a device reaches Outlook, iCloud and every other connector on their next run.
- If the phone also has the iCloud account and iCloud syncs two-way with Weaver, every contact shows twice. Use one account on the phone.

## Troubleshooting

- **"Unable to verify account" on iOS:** check `curl -si -X PROPFIND https://weaver.example.com/.well-known/carddav`. It should answer `401` with `WWW-Authenticate: Basic`. A `404` means the proxy isn't sending `/.well-known` to Weaver; a TLS error means the certificate is wrong.
- **Locked out:** five failed attempts lock that username's CardDAV logins for 15 minutes (the console has a separate counter). A device retrying an old password causes this; revoke that password or update the device. `GET /admin/auth-events` shows the attempts.
- Every CardDAV request is counted in `weaver_carddav_requests_total` on `/metrics`.
