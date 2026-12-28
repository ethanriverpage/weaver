# Syncing iCloud contacts

Weaver syncs your iCloud contacts over CardDAV on a schedule. A job can only pull (`import`), only push (`export`), or do both (`two_way`). Pushing works like Outlook's ([Microsoft Sync](Microsoft-Sync.md)): it needs a scope, and shows what it would change before you turn it on.

## 1. An app-specific password

At appleid.apple.com → Sign-In and Security → App-Specific Passwords, create one called "Weaver". iCloud doesn't accept your Apple ID password for CardDAV.

## 2. The account

```bash
curl -X POST https://weaver.example.com/admin/accounts \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"tenant_id": "default", "provider": "apple", "username": "you@icloud.com",
       "auth_mode": "basic", "secret_value": "abcd-efgh-ijkl-mnop"}'
```

The password is encrypted with `WEAVER_SECRET_KEY` and never returned (`has_secret: true` shows it's set). Note the `account_id`.

## 3. The job

```bash
curl -X POST https://weaver.example.com/admin/sync/jobs \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"name": "iCloud", "source_system": "icloud_carddav", "schedule_minutes": 30,
       "config": {"account_id": "<account_id>"}}'
```

That job only pulls. For two-way, add `"direction": "two_way"` and a scope to the config, e.g. `"all_contacts": true`, then use **Turn on…** on the Sync page: it shows what would change in iCloud first.

`POST /admin/sync/jobs/{job_id}/run` runs it now. Optional config:
- `server_url`: default `https://contacts.icloud.com/`. Any CardDAV server works.
- `addressbook_url`: by default Weaver uses the first address book it discovers; iCloud has one.
- `tag` / `address_book` / `all_contacts`, `apply`, `max_writes`, `max_change_percent`: as for Outlook.

## How it behaves

- **The first run** discovers the address book (iCloud puts it on a partition host such as `p42-contacts.icloud.com`) and imports every card.
- **Later runs** ask for changes since the last sync token and download only the cards whose ETag changed.
- **Matching:** cards are matched by `UID`, so contacts you imported earlier from an exported `.vcf` are updated, not duplicated. A card that shares an email or phone with another Weaver contact opens a merge review, and is merged right away when the first and last names match too ([Merging and Reviews](Merging-and-Reviews.md)).
- **Deletions:** a card deleted in iCloud deletes the contact in Weaver (restorable from Recently deleted) and, on their next runs, in your other address books. A two-way job that isn't turned on yet asks first.
- **Expired tokens:** when iCloud forgets the token, the next run reads everything again. Cards that are gone count as deleted.
- **Re-imports:** a re-import only replaces what that card owns. A change iCloud makes to a field you edited in Weaver opens a conflict, and your value is kept.
- **Photos:** iCloud doesn't put the image in the card; it gives a `gateway.icloud.com` URL that needs your Apple ID and app-specific password. The sync fetches it with the job's login, once per URL (later runs reuse the stored image), and makes the Exchange-safe copy, so the photo reaches Outlook too. Only `https://…icloud.com` URLs are fetched, image types only, up to 10 MB; a failed fetch is retried next run. Photos imported before this are filled in on the next run. Cards written back to iCloud name iCloud's own photo URL rather than re-uploading it (which would give it a new URL and a change every run); devices reading Weaver's CardDAV get the image itself. Photo URLs in other cards (a `.vcf` upload, other servers) are stored but never fetched.
- **Failures:** a wrong or revoked password fails the job with a message that names the app-specific password. Repeated failures open one `sync_failure` review.

## Pushing to iCloud

- **Whole cards.** CardDAV stores a card, not fields, so Weaver writes the whole card in the Apple profile (vCard 3.0 with `itemN.X-ABLabel` labels). The card's unknown `X-*` lines (anything iCloud or iOS added that Weaver doesn't model) are written back unchanged, so a Weaver edit doesn't strip them.
- **Creates** go to `<address book>/<UID>.vcf` with `If-None-Match: *`. The UID is the one the contact already has from an Apple source, otherwise its Weaver id.
- **Updates** are a `PUT` with `If-Match` and only happen when something iCloud holds actually differs. If the card changed on the phone since Weaver read it (412), Weaver reads it again and merges it three ways: a field changed only in iCloud is taken, a field changed on both sides is one conflict, and the contact is pushed again on the next run.
- **No loops.** iCloud rewrites cards it receives (its own `PRODID`, a `REV`, sometimes no ETag in the response). Weaver keeps the card it sent as the merge base and reads the new ETag, so iCloud's reformatting is never taken for an edit.
- **Middle names** are written as a related name labelled "middle", with none in the card's name, because Apple shows a middle name in the name everywhere. They are read back as the middle name. A card that has one in its name is rewritten by the next full export (at most a day later). Outlook, Google and vCard 4 keep the middle name in its own field.
- **Deletes** use `If-Match`. A contact deleted in Weaver, and the extra copy a merge leaves, are deleted in iCloud on the next run; a contact that was only untagged opens a `downstream_delete` review first.
- **One account on the phone.** With iCloud two-way, the phone can use the iCloud account alone; adding Weaver's CardDAV account as well shows every contact twice.
