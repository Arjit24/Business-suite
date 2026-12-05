#!/usr/bin/env bash
# Restore the accounts database from a restic backup. Run from this folder.
#
#   ./restore.sh --check [SNAPSHOT]   restore into a scratch database "accounts_restore",
#                                     compare row counts with the live one, drop it again.
#                                     Changes nothing live: the monthly restore drill.
#   ./restore.sh --live [SNAPSHOT]    replace the live database: stops the server, restores,
#                                     starts it again. Asks first.
#
# SNAPSHOT is a restic snapshot id; default the latest. List them with
#   docker compose run --rm restic snapshots
# The pepper and signing keys in .env must be the ones in use when the backup was made, or
# no number or token will work after the restore.
set -euo pipefail
cd "$(dirname "$0")"

mode="${1:-}"
snapshot="${2:-latest}"
case "${mode}" in
--check) target=accounts_restore ;;
--live) target=accounts ;;
*) sed -n '2,14p' "$0"; exit 2 ;;
esac

compose() { docker compose "$@"; }
psql_in() { compose exec -T db psql --username=accounts --dbname="$1" -v ON_ERROR_STOP=1 -qAt "${@:2}"; }

tables="business member device challenge failedattempt"
counts() {
    for table in ${tables}; do
        printf '%s %s\n' "${table}" "$(psql_in "$1" -c "SELECT count(*) FROM accounts_${table}")"
    done
}

if [ "${mode}" = "--live" ]; then
    read -r -p "Replace the LIVE accounts database with snapshot ${snapshot}? Type yes: " answer
    [ "${answer}" = "yes" ] || { echo "Stopped."; exit 1; }
    compose stop app jobs
fi

echo "Restoring snapshot ${snapshot} into database ${target}."
psql_in postgres -c "DROP DATABASE IF EXISTS ${target} WITH (FORCE)"
psql_in postgres -c "CREATE DATABASE ${target} OWNER accounts"
compose run --rm -T restic dump --tag accounts "${snapshot}" accounts.dump \
    | compose exec -T db pg_restore --username=accounts --dbname="${target}" --no-owner \
        --exit-on-error

if [ "${mode}" = "--check" ]; then
    echo "Rows in the backup, then in the live database (live may have more since the backup):"
    paste <(counts "${target}") <(counts accounts | cut -d' ' -f2) | column -t
    psql_in postgres -c "DROP DATABASE ${target}"
    echo "Restore check passed; the scratch database is gone again."
else
    compose start app jobs
    echo "Restored. The server is starting again; check /healthz through Cloudflare."
fi
