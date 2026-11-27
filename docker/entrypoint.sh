#!/bin/sh
# Bring the database up to date (saving a copy first if it is SQLite and an
# update has changes), then serve the app with waitress.
set -e
python manage.py backup --before-update
python manage.py migrate --noinput

set -- --listen="0.0.0.0:${PORT:-8000}" --threads="${SUITE_THREADS:-8}"
if [ "${SUITE_BEHIND_PROXY:-0}" = "1" ]; then
    # Only the reverse proxy should be able to reach the app's port.
    set -- "$@" --trusted-proxy="${SUITE_TRUSTED_PROXY:-*}" \
        --trusted-proxy-headers="x-forwarded-for x-forwarded-proto" --clear-untrusted-proxy-headers
fi
exec waitress-serve "$@" suite.wsgi:application
