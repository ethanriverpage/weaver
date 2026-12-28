# Configuration

All settings are environment variables. With Docker Compose they go in `.env`; start from [`.env.example`](https://github.com/ethanriverpage/weaver/blob/main/.env.example). Restart Weaver after a change.

## Core

| Variable | Default | |
|---|---|---|
| `WEAVER_ENV` | `local` | `production` turns on the startup safety checks and JSON logs and turns off `/docs`. `local` / `test` allow development defaults. |
| `WEAVER_BASE_URL` | `http://localhost:8000` | The public URL. Cookies are `Secure` when it's `https://`; the Microsoft redirect URI is derived from it. |
| `WEAVER_ADMIN_USERNAME` | `admin` | The operator, used for the console and as the CardDAV username |
| `WEAVER_ADMIN_PASSWORD` | — | Required outside local/test: 12+ characters, not a default. Hashed (argon2id); changing it ends every session. |
| `WEAVER_SECRET_KEY` | — | Required outside local/test (32+ characters). Encrypts integration secrets; back it up. |
| `WEAVER_DATABASE_URL` | SQLite at `data/weaver.db` | `postgresql+psycopg://user:pass@host/db` in production (compose sets it) |
| `WEAVER_DEFAULT_REGION` | `US` | How to read phone numbers written without a country code |
| `WEAVER_TIMEZONE` | `UTC` | The IANA time zone "today" is in for upcoming dates when the caller doesn't say (the console sends its own day), e.g. `America/New_York` |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | The proxy addresses whose `X-Forwarded-*` headers the container trusts |

## Docker Compose

Read by `docker-compose.yml`, not by Weaver itself.

| Variable | Default | |
|---|---|---|
| `POSTGRES_PASSWORD` | — | Required. The database password |
| `WEAVER_BIND`, `WEAVER_PORT` | `127.0.0.1`, `8000` | Where the published port listens |
| `BACKUP_DIR` | `./backups` | Where the nightly dumps go |
| `BACKUP_HOUR` | `3` | The hour (UTC) of the nightly dump |
| `BACKUP_KEEP_DAYS` | `14` | How long dumps are kept |

## Connected accounts

| Variable | Default | |
|---|---|---|
| `WEAVER_MS_CLIENT_ID` / `WEAVER_MS_CLIENT_SECRET` | — | The Entra app for Microsoft sync ([Microsoft Sync](Microsoft-Sync.md)) |
| `WEAVER_MS_TENANT` | `organizations` | The default Microsoft sign-in authority |
| `WEAVER_GOOGLE_CLIENT_ID` / `WEAVER_GOOGLE_CLIENT_SECRET` | — | The OAuth client for Google sync ([Google Sync](Google-Sync.md)) |

iCloud and other CardDAV servers need no settings: add the account in the console.

## Syncing and merging

| Variable | Default | |
|---|---|---|
| `WEAVER_AUTO_MERGE` | `true` | Merge same-name duplicates after each import ([Merging and Reviews](Merging-and-Reviews.md)) |
| `WEAVER_SCHEDULER` | `on` | The in-process sync scheduler (`off` on extra replicas) |
| `WEAVER_SCHEDULER_TICK_SECONDS` | `30` | How often it looks for due jobs |
| `WEAVER_JOB_LEASE_MINUTES` | `10` | How long a running job is held before another worker may take it over |

## Sign-in

| Variable | Default | |
|---|---|---|
| `WEAVER_SESSION_TTL_HOURS` | `336` | Console session lifetime |
| `WEAVER_OIDC_ISSUER`, `WEAVER_OIDC_CLIENT_ID`, `WEAVER_OIDC_CLIENT_SECRET` | unset | Single sign-on for the console ([Single Sign-On](Single-Sign-On.md)); the secret is optional for a public client |
| `WEAVER_OIDC_ALLOWED` | unset | Comma-separated subjects or verified emails that may sign in through it |
| `WEAVER_OIDC_NAME` | `single sign-on` | The button's label: "Sign in with …" |
| `WEAVER_OIDC_SCOPES` | `openid email profile` | The scopes Weaver asks the provider for |
| `WEAVER_PASSWORD_LOGIN` | `on` | `off` allows only single sign-on (ignored until single sign-on is configured) |

## Reminder notifications

| Variable | Default | |
|---|---|---|
| `WEAVER_NTFY_URL`, `WEAVER_NTFY_TOKEN` | unset | Reminder notifications to an ntfy topic URL (e.g. `https://ntfy.sh/your-topic`), with an optional access token |
| `WEAVER_SMTP_HOST`, `WEAVER_SMTP_PORT`, `WEAVER_SMTP_TLS`, `WEAVER_SMTP_USERNAME`, `WEAVER_SMTP_PASSWORD`, `WEAVER_SMTP_FROM`, `WEAVER_SMTP_TO` | port `587`, TLS `starttls` | Reminder notifications by email. Host, from and to (comma-separated) are required; TLS is `starttls`, `ssl` (port 465) or `none`; it logs in when a username and password are set |
| `WEAVER_MATRIX_HOMESERVER`, `WEAVER_MATRIX_TOKEN`, `WEAVER_MATRIX_ROOM` | unset | Reminder notifications to a Matrix room (a room id such as `!abc:example.org`), with a bot account's access token |
| `WEAVER_NOTIFY_DIGEST_HOUR` | unset | Also send a daily summary (counts only) at this local hour, 0–23 |

## Webhooks and feeds

| Variable | Default | |
|---|---|---|
| `WEAVER_WEBHOOK_ALLOWLIST` | empty | Webhook receivers on private, loopback or link-local addresses must be listed here: hosts (`n8n.lan`) or CIDRs (`10.0.0.0/8`), comma-separated |
| `WEAVER_WEBHOOK_DISABLE_AFTER` | `10` | Turn a webhook off (and open a review) after this many failed deliveries in a row |
| `WEAVER_FEED_RATE_PER_MINUTE` | `30` | Requests per minute per client IP on the public calendar-feed route |

## Operations

| Variable | Default | |
|---|---|---|
| `WEAVER_BACKUP_DIR` | unset (`/backups` in compose) | Where the backup volume is mounted read-only, to list and download the nightly dumps under Access |
| `WEAVER_LOG_FORMAT` | `json` (`text` in local) | One JSON object per line with request IDs, or text |
| `WEAVER_LOG_LEVEL` | `INFO` | |
| `WEAVER_AUTO_MIGRATE` | `true` | Migrate on startup (the container migrates in its entrypoint instead) |
| `WEAVER_TENANT_SLUG` | `default` | The CardDAV address-book home (`/carddav/addressbooks/<slug>/`) |
| `WEAVER_CARDDAV_REALM` | `Weaver CardDAV` | The Basic auth realm devices show |

## Development only

| Variable | Default | |
|---|---|---|
| `WEAVER_GRAPH_TRANSPORT` | `live` | `fake`: an in-memory mailbox per account (local/test only) |
| `WEAVER_GOOGLE_TRANSPORT` | `live` | `fake`: in-memory Google accounts (local/test only) |
| `WEAVER_TEST_DATABASE_URL` | unset | Run the test suite against this Postgres database instead of SQLite |
