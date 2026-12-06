#!/bin/sh
# serve: bring the database up to date, then run gunicorn (no access log).
# jobs:  run the daily jobs (manage.py prune) once a day, forever.
# Anything else runs as a command, e.g. `manage.py make_signing_key`.
set -e
case "${1:-serve}" in
serve)
    python manage.py migrate --noinput
    exec gunicorn --config deploy/gunicorn.conf.py server.wsgi:application
    ;;
jobs)
    while true; do
        python manage.py prune
        sleep 86400
    done
    ;;
*)
    exec "$@"
    ;;
esac
