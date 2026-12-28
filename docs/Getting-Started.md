# Getting Started with Weaver

This guide takes you from nothing to a running Weaver with your contacts in it.

## Table of Contents

1. [What Happens to Your Contacts](#what-happens-to-your-contacts)
2. [System Requirements](#system-requirements)
3. [Installation](#installation)
4. [Trying It Locally](#trying-it-locally)
5. [First Steps](#first-steps)
6. [Troubleshooting](#troubleshooting)

## What Happens to Your Contacts

1. **Import**: Weaver reads your contacts from a file or a connected account, and keeps the original data of each one
2. **Match**: Contacts that share an email, phone or name are flagged as possible duplicates. When the names agree too, they're merged, which you can undo
3. **Review**: Anything Weaver can't decide, such as two sources that disagree, waits on the Reviews page
4. **Preview**: Before a connection writes anything, you see what it would add, change and delete
5. **Sync**: Once you turn it on, changes and deletions flow both ways by themselves

**Nothing is written to a connected account until you turn that connection on.** After that, a deletion in one place is a deletion everywhere. Read [Common Gotchas](Common-Gotchas.md) first.

## System Requirements

- **Docker** with the Compose plugin
- **A hostname with HTTPS**, through a reverse proxy such as Caddy, nginx or Traefik. iOS only syncs contacts over HTTPS, and Microsoft and Google only return sign-ins to an HTTPS address (or `localhost`)

You can try the console and file imports on your own machine without HTTPS.

## Installation

1. Clone the repository:

```bash
git clone https://github.com/ethanriverpage/weaver.git
cd weaver
```

2. Create your settings:

```bash
cp .env.example .env
```

3. Edit `.env`. These four are required:

| Variable | Value |
|---|---|
| `POSTGRES_PASSWORD` | A password for the database. Use only letters, digits, `-` and `_`: it becomes part of a URL |
| `WEAVER_BASE_URL` | The address you'll use, such as `https://weaver.example.com` |
| `WEAVER_ADMIN_PASSWORD` | Your console password, at least 12 characters |
| `WEAVER_SECRET_KEY` | A random key, at least 32 characters. It encrypts the passwords and tokens of connected accounts |

This prints a value you can use for any of the secrets:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

> [!IMPORTANT]
> Keep a copy of `WEAVER_SECRET_KEY` somewhere safe. Without it, stored account passwords and tokens can't be decrypted, even from a backup.

4. Build and start Weaver:

```bash
docker compose up -d --build
```

This starts Postgres, Weaver, and a nightly backup.

5. Point your reverse proxy at `127.0.0.1:8000`. [Deployment](Deployment.md#2-reverse-proxy) has examples for Caddy, nginx and Traefik.

6. Sign in at `https://<your host>/console`, as `admin` unless you changed `WEAVER_ADMIN_USERNAME`.

## Trying It Locally

To look around first, set `WEAVER_BASE_URL=http://localhost:8000` in `.env`, start it as above, and open `http://localhost:8000/console`. Importing files works; phones need the HTTPS address.

## First Steps

An empty Weaver shows these steps on its Overview page.

1. **Connect a source** under **Integrations**, following its guide: [iCloud](iCloud-Sync.md), [Microsoft 365](Microsoft-Sync.md), [Google](Google-Sync.md) or [another CardDAV server](CardDAV-Servers.md). If you only have a file, use **Import** with a `.vcf` or `.csv`.
2. **Turn on its sync** on the **Sync** page. You see what it would change first.
3. **Add your phone** under **Access**, following [CardDAV Devices](CardDAV-Devices.md).
4. **Settle what's waiting** on the **Reviews** page.

Then check that a [backup](Deployment.md#3-backups-and-restore) was made, and that you can restore it.

## Troubleshooting

| Problem | What to do |
|---|---|
| Weaver stops at startup with "Refusing to start" | The message names the setting to fix, usually a short password or key. See `docker compose logs weaver` |
| "database migration failed" | Check that `POSTGRES_PASSWORD` hasn't changed since the first start: Postgres keeps the original |
| The iPhone says "Unable to verify account" | See [CardDAV Devices](CardDAV-Devices.md#troubleshooting) |
| Microsoft or Google refuses the sign-in | The redirect address registered there must match `WEAVER_BASE_URL` exactly |
| You're locked out | Five wrong passwords lock the username for 15 minutes |
| A connection paused itself | It would have changed too much at once. The review on the Reviews page says how much, and lets it through once |
