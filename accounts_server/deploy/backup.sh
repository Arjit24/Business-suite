#!/usr/bin/env bash
# Nightly backup: dump the accounts database and send it, encrypted by restic, to Cloudflare R2.
# Run from this folder (the systemd timer in systemd/ does): ./backup.sh
#
# The dump holds only what the server stores (HMACs of numbers, roles, device public keys,
# encrypted labels). It does NOT hold the pepper or signing keys, which live in .env and are
# backed up separately (docs/ACCOUNTS_SERVER.md, "Secrets").
set -euo pipefail
cd "$(dirname "$0")"

compose() { docker compose "$@"; }

# Make the repository on first use.
if ! compose run --rm -T restic cat config >/dev/null 2>&1; then
    echo "Making the restic repository."
    compose run --rm -T restic init
fi

compose exec -T db pg_dump --username=accounts --dbname=accounts --format=custom --compress=6 \
    | compose run --rm -T restic backup --stdin --stdin-filename accounts.dump \
        --tag accounts --host orvel-accounts --quiet

# Keep 14 daily, 8 weekly and 12 monthly backups.
compose run --rm -T restic forget --tag accounts --host orvel-accounts \
    --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune --quiet
# Read back a tenth of the data each night, so a broken repository shows up early.
compose run --rm -T restic check --read-data-subset=10% --quiet

echo "Backup done: $(compose run --rm -T restic snapshots --tag accounts --latest 1 --compact | tail -n 3 | head -n 1)"

# Tell the dead-man's switch; it alerts when these stop coming.
ping_url="$(grep -E '^BACKUP_PING_URL=' .env 2>/dev/null | cut -d= -f2- || true)"
if [ -n "${ping_url}" ]; then
    curl -fsS -m 10 --retry 3 -o /dev/null "${ping_url}"
fi
