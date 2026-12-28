#!/bin/sh
# Nightly pg_dump of the Weaver database into /backups, keeping BACKUP_KEEP_DAYS days.
# Runs in the `backup` compose service (the postgres image, so pg_dump matches the server).
set -eu
: "${BACKUP_HOUR:=3}"
: "${BACKUP_KEEP_DAYS:=14}"

dump() {
    file="/backups/weaver-$(date -u +%Y%m%dT%H%M%SZ).dump"
    pg_dump --format=custom --no-owner --file="$file.partial" && mv "$file.partial" "$file"
    echo "backup: wrote $file ($(du -h "$file" | cut -f1))"
    find /backups -name 'weaver-*.dump' -mtime +"$BACKUP_KEEP_DAYS" -print -delete
}

if [ "${1:-}" = "now" ]; then
    dump
    exit 0
fi
while true; do
    now=$(date -u +%s)
    next=$(date -u -d "today ${BACKUP_HOUR}:00" +%s)
    [ "$next" -le "$now" ] && next=$((next + 86400))
    echo "backup: next dump at $(date -u -d "@$next")"
    sleep $((next - now))
    dump || echo "backup: pg_dump failed" >&2
done
