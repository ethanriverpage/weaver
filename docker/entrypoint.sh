#!/bin/sh
# weaver-entrypoint serve    migrate the database, then serve (the default)
# weaver-entrypoint migrate  only migrate
# anything else              run it (e.g. `python -m app.db current`)
set -eu

migrate() {
    # Retries while the database comes up (compose waits for its healthcheck, but a bare
    # `docker run` or a Postgres restart might not).
    attempt=1
    until python -m app.db upgrade; do
        if [ "$attempt" -ge 10 ]; then
            echo "weaver: database migration failed after $attempt attempts" >&2
            exit 1
        fi
        attempt=$((attempt + 1))
        sleep 3
    done
}

case "${1:-serve}" in
    serve)
        migrate
        # --proxy-headers + FORWARDED_ALLOW_IPS: trust X-Forwarded-* from the reverse proxy only.
        exec uvicorn --factory app.main:create_app \
            --host 0.0.0.0 --port 8000 \
            --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
            --no-access-log
        ;;
    migrate)
        migrate
        ;;
    *)
        exec "$@"
        ;;
esac
