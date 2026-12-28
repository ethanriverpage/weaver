# Deploying Weaver

Weaver runs as one container next to Postgres, behind your reverse proxy. TLS isn't optional: iOS only syncs a CardDAV account over HTTPS, and Microsoft only redirects sign-ins to an HTTPS URL.

## 1. Start the stack

```bash
git clone https://github.com/ethanriverpage/weaver.git && cd weaver
cp .env.example .env        # fill in every "change-me"
docker compose up -d --build
docker compose ps           # db, weaver (healthy), backup
```

The compose project has three services:

| Service | What it does |
|---|---|
| `db` | Postgres 16; data in the `pgdata` named volume |
| `weaver` | Applies migrations (`python -m app.db upgrade`, with retries), then serves on port 8000 as user `weaver` (uid 10001). Its healthcheck calls `/health`. |
| `backup` | Runs `pg_dump` nightly at `BACKUP_HOUR` (UTC) into `BACKUP_DIR`, keeping `BACKUP_KEEP_DAYS` days |

The published port binds to `127.0.0.1:8000` by default (`WEAVER_BIND`, `WEAVER_PORT`), so only the reverse proxy on the same host can reach it. If the proxy runs elsewhere, bind to the LAN address and firewall the port.

Required in `.env`: `POSTGRES_PASSWORD`, `WEAVER_BASE_URL` (the public `https://` URL), `WEAVER_ADMIN_PASSWORD` (at least 12 characters, not a default), and `WEAVER_SECRET_KEY` (32+ characters, it encrypts integration secrets, **back it up**: without it, stored iCloud passwords and Microsoft tokens can't be decrypted). Weaver refuses to start in production without them. The full list is in [Configuration](Configuration.md).

## 2. Reverse proxy

The proxy has to:

- terminate TLS for the Weaver hostname;
- pass every HTTP method through, including WebDAV's `PROPFIND`, `REPORT` and `OPTIONS`;
- serve `/.well-known/carddav` from Weaver, at the root of that hostname (iOS looks there);
- send `X-Forwarded-For` / `X-Forwarded-Proto`, with `FORWARDED_ALLOW_IPS` in `.env` set to the proxy's address as Weaver sees it. When the proxy runs in another container on the same Docker host, that's usually its bridge address, and the default `172.16.0.0/12` covers Docker's ranges;
- optionally pass `X-Request-ID`: Weaver uses it in its logs and returns it, or generates one.

**Caddy**

```caddy
weaver.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

**nginx**

```nginx
server {
    listen 443 ssl http2;
    server_name weaver.example.com;
    ssl_certificate     /etc/ssl/weaver/fullchain.pem;
    ssl_certificate_key /etc/ssl/weaver/privkey.pem;
    client_max_body_size 60m;                 # contact uploads are capped at 50 MB

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Request-ID $request_id;
    }
}
```

nginx passes WebDAV methods through as-is. Don't add `dav_methods` or `limit_except` here.

**Traefik** (labels on the `weaver` service):

```yaml
labels:
  - traefik.enable=true
  - traefik.http.routers.weaver.rule=Host(`weaver.example.com`)
  - traefik.http.routers.weaver.entrypoints=websecure
  - traefik.http.routers.weaver.tls.certresolver=letsencrypt
  - traefik.http.services.weaver.loadbalancer.server.port=8000
```

When Traefik reaches the container over a Docker network instead of the published port, remove `ports:` from the service.

Check it from outside:

```bash
curl -s https://weaver.example.com/health                       # {"status":"ok"}
curl -si -X PROPFIND https://weaver.example.com/.well-known/carddav | head -1   # 401 (asks for the app password)
```

Then add the phone ([CardDAV Devices](CardDAV-Devices.md)).

## 3. Backups and restore

`backup` writes `weaver-<UTC timestamp>.dump` files (pg_dump custom format) to `BACKUP_DIR`. Take one now, or before an upgrade:

```bash
docker compose exec backup sh /usr/local/bin/weaver-backup now
```

Restore into a fresh database (stop Weaver first so nothing writes during the restore):

```bash
docker compose stop weaver
docker compose exec db dropdb -U weaver weaver
docker compose exec db createdb -U weaver weaver
docker compose exec -T db pg_restore -U weaver -d weaver --no-owner < backups/weaver-20261218T030000Z.dump
docker compose start weaver
```

**In the console.** The compose file also mounts `BACKUP_DIR` read-only into the app at `/backups` (`WEAVER_BACKUP_DIR`), so **Access → Backups and export** lists the dumps (newest first) and downloads one (admin only; `GET /admin/backups`, `GET /admin/backups/<name>`). Only `weaver-*.dump` files directly in that folder are served. The same panel downloads `GET /export/weaver`: one JSON document with every contact as stored, plus interactions, journal entries, reminders, relationship links, merge history, address books and settings. It's not a restore format, but it's readable without Weaver. Secrets are left out.

If you run the image without this compose file, mount the backup folder read-only and set `WEAVER_BACKUP_DIR` yourself; without it the panel says so and the rest works.

Copy `BACKUP_DIR` off the host as well (it's a plain directory, so restic, rsync or Backblaze all work). Keep `.env` (above all `WEAVER_SECRET_KEY`) alongside the dumps but separately protected.

## 4. Upgrades

```bash
git pull
docker compose exec backup sh /usr/local/bin/weaver-backup now
docker compose up -d --build weaver
docker compose logs -f weaver      # migrations run first; then "Started server process"
```

Migrations only move forward. To roll back, restore the backup taken before the upgrade and run the previous image.

## 5. Monitoring and logs

- `GET /health`: liveness, no credentials, reveals nothing.
- `GET /metrics`: Prometheus text, read scope. Create a read-only token (`POST /admin/api-tokens` with `"scopes": ["read"]`) and point Prometheus at it:

  ```yaml
  - job_name: weaver
    scheme: https
    authorization:
      credentials_file: /etc/prometheus/weaver-token
    static_configs:
      - targets: ["weaver.example.com"]
  ```

  Useful series:
  - `weaver_sync_jobs{state="due"}` (queue depth) and `{state="failing"}`
  - `weaver_sync_last_success_timestamp_seconds` (alert when it's too old)
  - `weaver_reviews_open` (things waiting for you)
  - `weaver_carddav_requests_total` (phones syncing)
  - `weaver_http_requests_total` / `weaver_http_request_duration_seconds`
- Logs are one JSON object per line on stdout (`docker compose logs weaver`), each with the request's `request_id`. Access lines show the route template (`/contacts/{contact_id}`), never query strings or bodies. Set `WEAVER_LOG_FORMAT=text` for human-readable lines and `WEAVER_LOG_LEVEL=DEBUG` for more detail.

## 6. One replica

The in-process scheduler runs sync jobs. Job leases make it safe to run several replicas, but one is plenty. If you do run more, set `WEAVER_SCHEDULER=off` on all but one.
