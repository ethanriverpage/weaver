# Importing and Exporting

## Importing

| Source | How |
|---|---|
| Apple Contacts / iCloud (or any vCard 2.1–4.0 file) | Upload the `.vcf` to `POST /contacts/import/file`, or send the text to `POST /contacts/import/apple` |
| Google Contacts CSV (legacy "Google CSV" or the current export) | Upload the `.csv` to `POST /contacts/import/file`, or send the text to `POST /contacts/import/google` |
| iCloud (scheduled sync over CardDAV) | Add an `apple` account and an `icloud_carddav` sync job ([iCloud Sync](iCloud-Sync.md)) |
| Nextcloud, Fastmail, Radicale or any CardDAV server (two-way) | Add a `carddav` account and a `carddav` sync job ([CardDAV Servers](CardDAV-Servers.md)) |
| Google Contacts (two-way) | Connect the account and run a `google_people` sync job ([Google Sync](Google-Sync.md)) |
| Microsoft 365 / Outlook mailboxes | Connect the mailbox and run a `microsoft_365` sync job ([Microsoft Sync](Microsoft-Sync.md)) |

Each import returns a report: created, updated, unchanged, failed and tombstoned counts, with one item per card or row. Uploads are capped at 50 MB and decoded as UTF-8, falling back to Windows-1252.

- **Re-importing is safe.** Each card is keyed by its `UID` (then `X-ABUID`, then a content hash). An unchanged card is a no-op, and a changed one updates its contact in place. Every distinct payload is kept in `source_record_revisions`.
- **A re-import only replaces what that card owns.** Emails, phones and other values that came from another source or that you added in Weaver are kept. If the card changes a name or title that you edited in Weaver (or that another source set), Weaver opens a conflict and keeps your value.
- **Possible duplicates.** A new card that shares an email or phone with an existing contact is flagged `needs-review` and a merge review is opened. If the first and last names match too, Weaver merges the two right after the import; *Undo merge* reverses it, and `WEAVER_AUTO_MERGE=false` turns it off. See [Merging and Reviews](Merging-and-Reviews.md).
- **A file never deletes anybody by itself.** With `full_snapshot=true`, contacts whose cards are missing from the file are tombstoned and queued for review. Importing the card again clears the tombstone.
- Every original line stays available at `GET /contacts/{id}/raw`. Photo URLs (`PHOTO;VALUE=uri`) are stored but never fetched.

## Exporting

`GET /export/{target}` downloads every active contact as one file; `GET /contacts/{id}/export/{target}` downloads one. In the console, **Access → Backups and export** has the `apple` and `google` files.

| Target | Format | Use it for |
|---|---|---|
| `apple` | vCard 3.0 (`.vcf`) | Apple Contacts / iCloud. Labels, missing birth years, photos and every unknown `X-*` line from an Apple export come back as they were. |
| `vcard` | vCard 4.0 (`.vcf`) | DAVx5, Thunderbird and other standard clients |
| `google` | Google Contacts CSV | Importing into Google Contacts by hand |
| `microsoft` | Graph contact JSON | What Graph sync sends to Outlook |

Both vCard profiles re-import into exactly the same contact. Google CSV and Graph can't hold everything: Graph gets the rest as a "Weaver" block at the end of the contact's notes, which Weaver removes again when it reads the contact back.

## Backups and the full export

**Access → Backups and export** lists the nightly database dumps and downloads them (`GET /admin/backups`, mounted read-only through `WEAVER_BACKUP_DIR`; see [Deployment](Deployment.md)). It also downloads `GET /export/weaver`, everything as one JSON document. That includes what no vCard carries: interactions, journal, reminders, relationship links, keep in touch, archive state, merge history and settings. Passwords and tokens are left out. Both need the admin scope.
