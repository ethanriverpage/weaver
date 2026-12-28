# Weaver

## What is Weaver?

Weaver is a self-hosted contact hub. It keeps one trusted copy of everyone you know, pulled from iCloud, Microsoft 365, Google, other CardDAV servers and exported files, without losing the details each source keeps. It serves that copy back to your phone over CardDAV, to the address books it came from, to exports, and to AI agents through a small API.

It also remembers what an address book can't: when you last talked, what you talked about, who knows whom, and who you meant to call.

## Getting Started

New to Weaver? Start here:

1. **[Getting Started](Getting-Started.md)** - Install Weaver, sign in, and connect your first source
2. **[Common Gotchas](Common-Gotchas.md)** - Behaviors worth knowing before you connect real accounts
3. **[Deployment](Deployment.md)** - Reverse proxy and TLS, backups and restore, upgrades, monitoring

## Documentation

### Connecting Your Contacts

- **[iCloud Sync](iCloud-Sync.md)** - iCloud contacts, both ways
- **[Microsoft Sync](Microsoft-Sync.md)** - Outlook and Exchange mailboxes, both ways, and Outlook calendars
- **[Google Sync](Google-Sync.md)** - Google Contacts, both ways
- **[CardDAV Servers](CardDAV-Servers.md)** - Nextcloud, Fastmail, Radicale, Baïkal and others, both ways
- **[CardDAV Devices](CardDAV-Devices.md)** - Your iPhone, Mac, Android phone or Thunderbird
- **[Importing and Exporting](Importing-and-Exporting.md)** - `.vcf` and `.csv` files, and the full export

### Using Weaver

- **[The Console](Console.md)** - What each screen does
- **[Contacts](Contacts.md)** - Editing, history, profile fields and the archive
- **[Merging and Reviews](Merging-and-Reviews.md)** - Duplicates, conflicts and undo
- **[Relationships](Relationships.md)** - Linked relationships and the network graph
- **[Interactions and the Journal](Interactions-and-Journal.md)** - Calls, meetings and notes
- **[Reminders](Reminders.md)** - Reminders, keep in touch and notifications
- **[Calendars and Dates](Calendars.md)** - Meetings as interactions, birthdays and calendar feeds

### Integrating

- **[Agent API](Agent-API.md)** - The API for assistants and scripts
- **[Webhooks](Webhooks.md)** - Events for n8n, Home Assistant and your own services

### Running Weaver

- **[Configuration](Configuration.md)** - Every environment variable
- **[Access and Security](Access-and-Security.md)** - Passwords, tokens and lockouts
- **[Single Sign-On](Single-Sign-On.md)** - Authentik, Authelia, Pocket ID and other OIDC providers

### Reference

- **[FAQ](FAQ.md)** - Frequently asked questions
- **[Design Decisions](Design-Decisions.md)** - Why Weaver works the way it does
- **[Architecture](Architecture.md)** - How it's built
- **[Contact Formats](Contact-Formats.md)** - Apple, Google and Exchange contact formats

## License

This project is licensed under the MIT License. It is provided as-is.
