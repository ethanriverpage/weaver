# Frequently Asked Questions

## General

### Who is Weaver for?

Someone who runs their own services and wants one address book they control. It has a single operator: there are no user accounts to share it with a household or a team.

### Does it replace iCloud or Google Contacts?

It can, or it can sit between them. Every connected address book is a peer: a change in any of them reaches the others through Weaver.

### Does anything leave my server?

Your contacts go only to the accounts, devices, webhooks and notification channels you connect. Weaver has no telemetry. The console loads everything it needs, fonts included, from your own server.

### Do I need HTTPS?

For a phone, yes, and for Microsoft or Google sign-in anywhere but `localhost`. To try the console and import files on your own machine, no.

## Syncing

### Will Weaver change my contacts as soon as I connect an account?

No. A new connection can read, but it writes nothing until you turn it on, and you see what it would change first.

### How quickly does a change show up?

Each connection syncs on its own schedule, which you choose. **Sync now** on the Sync page doesn't wait. Phones decide for themselves when to check; on an iPhone, pull down in the Contacts list.

### What if two places change the same thing?

Weaver opens a conflict review with both values and doesn't push that contact until you choose. Changes to different fields are combined.

### Can I undo a sync?

Yes. The activity list on the Sync page undoes a run, and each contact's History restores any earlier version.

### Can I sync only some contacts?

Yes. Give a connection a tag, and it only exports contacts with that tag. Devices can get tag-filtered address books too.

## Data

### Does Weaver lose details other apps don't understand?

No. It keeps each source's original data, including fields it doesn't know, and writes them back to that source.

### Can I get everything out again?

Yes: vCard 3.0 or 4.0, Google CSV, or one JSON document with everything including your notes. See [Importing and Exporting](Importing-and-Exporting.md).

### Can I run it without Postgres?

SQLite works for development and tests. Use Postgres for real data; the Compose file and the backups expect it.

## Agents

### What can an AI agent do?

With a `read` token, search and read. With `write`, also add and edit contacts, notes, interactions and reminders. It can't delete or merge anything, and every edit carries the token's name in the contact's history.
