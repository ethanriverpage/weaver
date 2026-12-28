# Syncing with other CardDAV servers

Weaver syncs both ways with any CardDAV server: Nextcloud, Fastmail, Radicale, Baïkal, SOGo and others. It runs on the same engine as iCloud (see [iCloud Sync](iCloud-Sync.md)). This is the opposite direction from [CardDAV Devices](CardDAV-Devices.md), where your phone connects to Weaver: here Weaver is the client and the server holds an address book.

## 1. Add the account

In the console, open **Integrations → Nextcloud, Fastmail and other CardDAV** and enter the login and an app password. With the API:

```bash
curl -X POST https://<host>/admin/accounts -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "tenant_id": "default", "provider": "carddav", "username": "<login>", "auth_mode": "basic", "secret_value": "<app password>"
}'
```

The password is encrypted with `WEAVER_SECRET_KEY` and never returned.

## 2. Find the address book

In the console, click **Add a sync job** on the account, enter the server, then click **Find address books**. With the API:

```bash
curl -X POST https://<host>/admin/carddav/discover -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"account_id": "<account_id>", "server_url": "https://cloud.example.com/remote.php/dav"}'
```

Discovery follows `/.well-known/carddav`, then `current-user-principal`, then `addressbook-home-set`, and lists each address book with:

- its URL;
- whether it supports `sync-collection` (Weaver falls back to comparing ETags when it doesn't);
- the vCard versions it advertises;
- the `dialect` an automatic job would write.

## 3. Create the job

```bash
curl -X POST https://<host>/admin/sync/jobs -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "name": "Nextcloud",
  "source_system": "carddav",
  "direction": "two_way",
  "schedule_minutes": 30,
  "config": {"account_id": "<account_id>", "server_url": "https://cloud.example.com/remote.php/dav", "addressbook_url": "<from discovery>", "tag": "nextcloud"}
}'
```

- `addressbook_url` is optional. Without it, the job uses the first address book discovery finds.
- `direction`, the export scope (`tag`, `address_book` or `all_contacts`), `apply` (set by turning the connection on), `max_writes` and `max_change_percent` work as on every connector.
- `dialect` sets the vCard flavour Weaver writes:
  - `auto` (default): Apple's vCard 3.0 profile for iCloud servers, vCard 4.0 where the address book advertises it in `supported-address-data`, and 3.0 otherwise (RFC 6352's default).
  - `vcard`: always vCard 4.0.
  - `apple`: always 3.0 with Apple-style labels.

  Cards are always read whatever their version. Lines Weaver doesn't know (`X-…`) are kept and written back.

Records from these servers have the source `carddav`. Each account is its own namespace, so the same card in two places isn't confused. Existing `icloud_carddav` jobs are unchanged.

## Servers

| Server | Server URL | Notes |
|---|---|---|
| **Nextcloud** | `https://<host>/remote.php/dav` | Create an app password under Settings → Security → Devices & sessions. Each address book is listed (Contacts, plus any you made). Advertises vCard 3.0 and 4.0, so `auto` writes 4.0. |
| **Fastmail** | `https://carddav.fastmail.com` | Create an app password under Settings → Privacy & Security → App passwords, with CardDAV access. The default book is "Personal". |
| **Radicale** | its root, e.g. `http://radicale.lan:5232/` | The htpasswd login. Create an address book with a client first, or let your client create one. Weaver's own tests sync against Radicale. |
| **Baïkal / SabreDAV** | `https://<host>/dav.php` | The user's login. |

Self-hosted servers on your LAN need no allowlist. The CardDAV client isn't subject to the webhook address guard.

## When something goes wrong

- **401:** the login or app password is wrong. Update the account (`POST /admin/accounts` with the same login replaces the secret).
- **"didn't name a principal":** the server URL isn't the DAV root. Try the server's documented CardDAV address, or put the address book's URL straight into `addressbook_url`.
- **A full resync:** when the server forgets Weaver's sync token, the next run starts over. Cards that are gone become tombstones with a review, as with iCloud.
