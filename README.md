<div align="center">

# **weav·er** _/ˈwēvər/_ · _noun_ · one who interlaces separate threads into a single cloth

**One trusted copy of everyone you know, in sync with every address book you use**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/ethanriverpage/weaver/actions/workflows/ci.yml/badge.svg)](https://github.com/ethanriverpage/weaver/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Linting: Ruff](https://img.shields.io/badge/linting-ruff-261230.svg)](https://github.com/astral-sh/ruff)
[![Self-hosted: Docker](https://img.shields.io/badge/self--hosted-docker-2496ED.svg)](../../wiki/Deployment)
[![GitHub Issues](https://img.shields.io/github/issues/ethanriverpage/weaver)](https://github.com/ethanriverpage/weaver/issues)

[Features](#key-features) • [Quick Start](#quick-start) • [Documentation](../../wiki) • [Sources](#supported-sources-and-devices) • [Contributing](CONTRIBUTING.md)

</div>

## What is Weaver?

Weaver is a self-hosted contact hub.

It pulls your contacts from iCloud, Microsoft 365, Google, other CardDAV servers and exported files into one copy, without losing the details each source keeps. It serves that copy back to your phone, to the address books it came from, and to AI agents through a small API.

It also remembers what an address book can't: when you last talked, what about, who knows whom, and who you meant to call.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img src="docs/images/overview-light.png" alt="The Weaver console: reminders due, upcoming birthdays, reviews waiting and recent sync activity">
</picture>

## Key Features

<table>
<tr>
<td width="50%">

**Lossless**

- Keeps every source's original data
- Knows where each value came from
- Gives each source its own format back

</td>
<td width="50%">

**Two-Way Sync**

- iCloud, Outlook, Google and CardDAV
- Shows what it would change before you turn it on
- Combines edits, and asks when they conflict

</td>
</tr>
<tr>
<td width="50%">

**Reversible**

- Full history of every contact
- Undo syncs, merges and deletions
- Stops a sync that would change too much

</td>
<td width="50%">

**On Every Device**

- Built-in CardDAV server
- iPhone, Mac, Android and Thunderbird
- A separate password for each device

</td>
</tr>
<tr>
<td width="50%">

**A Personal CRM**

- Interactions, journal and reminders
- Keep-in-touch nudges and birthdays
- A graph of who knows whom

</td>
<td width="50%">

**Open to Your Tools**

- API for AI agents and scripts
- Webhooks and calendar feeds
- ntfy, email and Matrix notifications

</td>
</tr>
</table>

<table>
<tr>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/reviews-dark.png">
  <img src="docs/images/reviews-light.png" alt="Two possible duplicates compared side by side before merging">
</picture>

**Compare duplicates before you merge**

</td>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/network-dark.png">
  <img src="docs/images/network-light.png" alt="A graph of people linked by relationships and shared meetings">
</picture>

**See who knows whom**

</td>
</tr>
</table>

<sub>The people in these screenshots are made up.</sub>

## Before You Connect an Account

> [!CAUTION]
> Once you turn a connection on, Weaver changes and deletes contacts in that account. It previews the first sync and keeps a history, but **I am not responsible for any data loss**. Export your contacts from every account first, and read [Common Gotchas](../../wiki/Common-Gotchas).

> [!WARNING]
> This codebase was created with the assistance of AI. Review and test it before trusting it with data you can't replace.

## Supported Sources and Devices

| Platform | How | Direction | Guide |
|----------|-----|-----------|-------|
| **Apple** | iCloud Contacts | Two-way | [iCloud Sync](../../wiki/iCloud-Sync) |
| **Microsoft** | Outlook and Exchange mailboxes | Two-way | [Microsoft Sync](../../wiki/Microsoft-Sync) |
| | Outlook calendars, as interactions | Import | [Calendars](../../wiki/Calendars) |
| **Google** | Google Contacts | Two-way | [Google Sync](../../wiki/Google-Sync) |
| **CardDAV servers** | Nextcloud, Fastmail, Radicale, Baïkal and others | Two-way | [CardDAV Servers](../../wiki/CardDAV-Servers) |
| **Devices** | iPhone, iPad, Mac, DAVx5, Thunderbird | Two-way, read-only by default | [CardDAV Devices](../../wiki/CardDAV-Devices) |
| **Files** | vCard 2.1–4.0 and Google CSV | Import and export | [Importing and Exporting](../../wiki/Importing-and-Exporting) |
| **Calendars** | Any ICS address, as interactions | Import | [Calendars](../../wiki/Calendars) |

## Quick Start

You need Docker with Compose. To sync a phone, you also need a hostname with HTTPS.

```bash
git clone https://github.com/ethanriverpage/weaver.git
cd weaver
cp .env.example .env          # set the two passwords, WEAVER_SECRET_KEY and WEAVER_BASE_URL
docker compose up -d --build  # Postgres, Weaver and nightly backups
```

Put it behind your reverse proxy ([examples](../../wiki/Deployment#2-reverse-proxy)) and sign in at `https://<host>/console`. The Overview page walks you through connecting a source, turning on its sync and adding your phone.

> [!TIP]
> To try it on your own machine first, set `WEAVER_BASE_URL=http://localhost:8000` and open `http://localhost:8000/console`. See the [Getting Started Guide](../../wiki/Getting-Started) for details.

## Documentation

Everything is in the **[wiki](../../wiki)**. Good places to start:

- **[Getting Started](../../wiki/Getting-Started)** - Installation, first steps and [troubleshooting](../../wiki/Getting-Started#troubleshooting)
- **[The Console](../../wiki/Console)** - What each screen does
- **[Deployment](../../wiki/Deployment)** - Reverse proxy, backups and upgrades
- **[Configuration](../../wiki/Configuration)** - Every environment variable
- **[Agent API](../../wiki/Agent-API)** - For assistants and scripts
- **[FAQ](../../wiki/FAQ)** and **[Design Decisions](../../wiki/Design-Decisions)** - Why Weaver works the way it does

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, tests and how to submit a change. Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

The console bundles the Barlow Condensed and Source Serif 4 fonts, under the [SIL Open Font License](frontend/public/licenses/).

**Disclaimer**: This project is provided as-is for personal use in managing your own contacts. It is not affiliated with Apple, Google or Microsoft.
