# Common Gotchas

Behaviors you should know before you connect real accounts.

## A Deletion Travels

**Gotcha**: Once connections are on, deleting a contact in one place deletes it in all of them.

**Why it matters**: Deleting somebody on your phone also removes them from iCloud, Outlook and Google.

**What to do**: Deleted contacts wait in **Contacts → Recently deleted**, and restoring one creates it again everywhere. To put someone out of sight without deleting them, use **Archive**.

## Same-Name Duplicates Merge by Themselves

**Gotcha**: After an import, contacts that share an email or phone and have the same name are merged without asking. So are two contacts from different sources with the same full name, unless their companies differ.

**Why it matters**: A parent and child with the same name and a shared landline look like one person. So do two friends with the same name, one in iCloud and one in Outlook.

**What to do**: *Undo merge* gives each contact back as it was. Mark shared numbers as shared so they stop matching, or set `WEAVER_AUTO_MERGE=false` to decide every merge yourself.

**Related**: See [Merging and Reviews](Merging-and-Reviews.md)

## Contacts Show Twice on the Phone

**Gotcha**: An iPhone with both an iCloud account and Weaver's account shows everyone twice.

**Why it matters**: Weaver and iCloud each hold the full address book once iCloud syncs both ways.

**What to do**: Turn Contacts on for only one of them.

## Losing the Secret Key Loses the Connections

**Gotcha**: A database backup isn't enough to restore connected accounts.

**Why it matters**: Their passwords and tokens are encrypted with `WEAVER_SECRET_KEY`, which isn't in the backup.

**What to do**: Store the key separately from the backups. If it's gone, your contacts are still fine, but every account has to be connected again.

## Google Disconnects After a Week

**Gotcha**: Google sync stops every seven days.

**Why it matters**: Google expires sign-ins of an app whose publishing status is *Testing*.

**What to do**: Publish your OAuth app. You don't need Google's verification for your own use. See [Google Sync](Google-Sync.md).

## Big Changes Stop a Sync

**Gotcha**: A connection pauses when one run would change more than a quarter of its records.

**Why it matters**: This keeps a wiped address book from emptying the others, but a large edit you meant triggers it too.

**What to do**: Open the review it leaves, check the number, and choose **Allow once and resume**.

## Devices Are Read-Only at First

**Gotcha**: Edits made on a newly added phone don't stick.

**What to do**: Tick **Can edit contacts** for the device under **Access**. See [CardDAV Devices](CardDAV-Devices.md#editing-on-a-device).

## Notes and Interactions Stay in Weaver

**Gotcha**: Journal entries, interactions, reminders and relationship links never reach your phone or address books.

**Why it matters**: Private notes about people don't end up on other services. It also means they exist only in Weaver, so back it up.
