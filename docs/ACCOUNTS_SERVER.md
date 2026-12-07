# Running the accounts server

The Orvel accounts server (`accounts_server/`, plan in `docs/PHASE8_ACCOUNTS.md`) runs on one
netcup VPS behind Cloudflare at `accounts.ariv24.com`. This is the runbook: setting the host up,
the Cloudflare settings, deploying, backups and restores, monitoring, and keys.

Everything for the VPS is in `accounts_server/deploy/`:

| File | What |
|---|---|
| `Dockerfile` | The server image (Python 3.12, gunicorn). Built from `accounts_server/`. |
| `compose.yml` | `app` (migrate, then gunicorn), `db` (Postgres 16), `jobs` (`manage.py prune` daily), `caddy` (port 443), `restic` (backups, run on demand). |
| `Caddyfile` | TLS with the Cloudflare Origin CA certificate; only Cloudflare's client certificate is accepted (Authenticated Origin Pulls). No access log. |
| `gunicorn.conf.py` | One worker with 8 threads (rate limits are counted in memory, per process); no access log. |
| `env.example` | Every setting, with placeholders. The real file is `deploy/.env` on the VPS only. |
| `backup.sh`, `restore.sh` | Database to restic on Cloudflare R2, and back. |
| `host/` | systemd units (nightly backup, firewall) and `cloudflare-firewall.sh`. |
| `test-certs.sh`, `smoke-test.sh`, `compose.local.yml` | Local testing only (see "Trying it locally"). |

## Privacy rules this setup keeps

The server stores no personal data and logs no visitor. Keep it that way when changing anything
here:

- **No access logs anywhere.** gunicorn's access log is off; the Caddy site has no `log`
  directive; Caddy's own error log drops the address, port, headers and TLS details from
  requests; Django's log goes through `accounts.log` (drops the request, blanks addresses).
  Postgres doesn't log connections (its default). Never add `log` to the Caddyfile or
  `--access-logfile` to gunicorn, and never turn on Cloudflare Logpush or Web Analytics for
  the hostname.
- **`CF-Connecting-IP` is used only for rate limits**, counted in memory under a salted hash
  (`accounts.ratelimit`). It can be trusted because only Cloudflare can connect (see below).
  Caddy also removes `X-Forwarded-For`.
- **Secrets live only in `deploy/.env` on the VPS** (and in the owner's offline copies). Never
  in the repo, the image, the database or the backups.

## 1. The VPS

A netcup VPS with Debian 12 (or Ubuntu 24.04). Commands are run as root unless they say
otherwise. Replace `you` with your user name.

### SSH with keys only

On your computer, make a key if you have none (`ssh-keygen -t ed25519`), then copy it to the
VPS while password sign-in still works:

```bash
ssh-copy-id root@VPS_ADDRESS
```

On the VPS, make your own user and switch SSH to keys only:

```bash
adduser you && usermod -aG sudo you
mkdir -p /home/you/.ssh && cp /root/.ssh/authorized_keys /home/you/.ssh/
chown -R you:you /home/you/.ssh && chmod 700 /home/you/.ssh && chmod 600 /home/you/.ssh/authorized_keys
cat > /etc/ssh/sshd_config.d/10-orvel.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers you
EOF
sshd -t && systemctl reload ssh
```

Before closing the root session, check `ssh you@VPS_ADDRESS` works from another terminal and
that `ssh -o PubkeyAuthentication=no you@VPS_ADDRESS` is refused. Keep netcup's console (SCP)
login for emergencies.

### Firewall

```bash
apt install -y ufw
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw enable
```

Docker's published ports skip ufw, so port 443 is filtered separately, in Docker's
`DOCKER-USER` chain, to Cloudflare's address ranges only (step 3 installs it). Port 80 is not
published at all.

### Automatic security updates

```bash
apt install -y unattended-upgrades
dpkg-reconfigure -plow unattended-upgrades   # answer Yes
cat > /etc/apt/apt.conf.d/52orvel-reboot <<'EOF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
EOF
```

The containers restart by themselves after a reboot (`restart: unless-stopped`). The images
get their security fixes when you update (section 5), at least once a month.

Also: `timedatectl` should say the clock is synchronised (tokens carry times), and the
hostname should not name the business or anyone.

### Docker

Install Docker Engine and the compose plugin from Docker's own apt repository
(docs.docker.com/engine/install/debian), then cap container log sizes:

```bash
cat > /etc/docker/daemon.json <<'EOF'
{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }
EOF
systemctl restart docker
```

### Sharing a VPS with other sites

The server can live beside other apps. What changes when something else already answers on
ports 80 and 443 (another Caddy, nginx, Traefik), for sites that visitors reach directly:

- **Its own port.** Set `ACCOUNTS_HTTPS_PORT=8443` in `.env` (one of the ports Cloudflare
  proxies). The accounts server keeps its own Caddy, with the origin-pull check and no logs;
  don't route it through the other proxy, which may log requests and doesn't check
  Cloudflare's certificate.
- **A Cloudflare Origin Rule** (Rules → Origin Rules): hostname equals `accounts.ariv24.com` →
  destination port **8443**. Visitors and the app still use `https://accounts.ariv24.com/`.
- **The firewall on that port only.** Set `Environment=ORVEL_ACCOUNTS_PORT=8443` in
  `/etc/systemd/system/orvel-accounts-firewall.service` before enabling it (section 3).
  Left at 443 it would let only Cloudflare reach the other sites too. Open the port in ufw for
  the record (`ufw allow 8443/tcp comment 'orvel accounts, Cloudflare only'`); Docker's
  published ports skip ufw, so the `DOCKER-USER` filter is what actually guards it.
- **Leave the host's own settings as they are** where they already meet this section: SSH keys
  only, ufw, unattended upgrades (automatic reboots are optional: they restart every app).
  Merge the log limits into an existing `/etc/docker/daemon.json` rather than replacing it;
  `"log-driver": "journald"` is fine (journald caps its own size).
- **Cloudflare settings are per hostname where they can be:** records for the other sites can
  stay "DNS only"; Full (strict), Authenticated Origin Pulls and the rules in section 2 only
  act on proxied hostnames.
- **The trade-off:** a hole in another app on the same host could reach `.env` (the pepper and
  signing key). If that host grows, move the server to its own VPS: restore from the R2
  backups (section 4, "A new VPS") and point the DNS record at it; apps notice nothing.

## 2. Cloudflare

In the Cloudflare dashboard for the `ariv24.com` zone:

1. **DNS:** an `A` record (and `AAAA` if the VPS has IPv6) `accounts` → the VPS address,
   **Proxied** (orange cloud).
2. **SSL/TLS → Overview:** encryption mode **Full (strict)**.
3. **SSL/TLS → Origin Server → Create Certificate:** RSA or ECDSA, hostname
   `accounts.ariv24.com`, 15 years. Save the certificate as `deploy/certs/origin.pem` and the
   private key as `deploy/certs/origin.key` on the VPS (`chmod 600 origin.key`). Cloudflare
   shows the key once.
4. **SSL/TLS → Origin Server → Authenticated Origin Pulls:** on. Save Cloudflare's
   origin-pull CA (linked from that page; developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull)
   as `deploy/certs/origin-pull-ca.pem`. Caddy refuses every connection that doesn't present
   a certificate signed by it.
   *Stronger, when there's time:* the zone-wide certificate is the same for every Cloudflare
   customer, so another Cloudflare account could aim its own hostname at our address. The Host
   check (Caddy serves only `accounts.ariv24.com`, Django's `ALLOWED_HOSTS`) still applies.
   Per-hostname Authenticated Origin Pulls uses our own client certificate instead: make a CA
   and a client certificate (as `test-certs.sh` does locally), upload the client certificate
   and key through Cloudflare's API (`origin_tls_client_auth/hostnames`), and put our CA in
   `origin-pull-ca.pem`.
5. **SSL/TLS → Edge Certificates:** Always Use HTTPS on, minimum TLS 1.2. HSTS comes from the
   server itself (one year, this hostname only).
6. **Caching → Cache Rules:** one rule, hostname equals `accounts.ariv24.com` → **Bypass
   cache**. Tokens and challenges must never be cached.
7. **Security:** the app calls `/v1/` without a browser, so it can't pass challenges.
   Bot Fight Mode off for the zone (or a skip rule for this hostname), and a WAF custom rule
   for hostname `accounts.ariv24.com` and path starting with `/v1/` → **Skip** the managed
   challenges, Browser Integrity Check and Security Level. Rate limiting is done by the server.
8. **No analytics or logs:** Web Analytics off for this hostname (don't add the beacon),
   Zaraz off, no Logpush jobs, no Workers on the route. Cloudflare still sees visitors'
   addresses as our provider; the privacy page (step 5) says so.
9. **Turnstile:** add a widget for `accounts.ariv24.com` (Managed). Its site key and secret
   go in `.env` (`ACCOUNTS_TURNSTILE_SITE_KEY`, `ACCOUNTS_TURNSTILE_SECRET`).
10. **R2:** a bucket for backups (e.g. `orvel-accounts-backups`, no public access), and an R2
    API token with **Object Read & Write on that bucket only**. Note the account id, access
    key id and secret for `.env`.

## 3. Deploying

Put the code in `/opt/orvel-accounts` (a clone of the repository with a read-only deploy key,
or a copy of `accounts_server/` there: `rsync -a --exclude .venv accounts_server you@VPS:/opt/orvel-accounts/`).

```bash
cd /opt/orvel-accounts/accounts_server/deploy
docker build -f Dockerfile -t orvel-accounts:latest ..
docker run --rm orvel-accounts python manage.py make_signing_key
```

The first line printed is the signing key (`k4.secret.…`); the `# public:` line is its public
key. Save that line as `core/account_keys/production.pub` in the repository and commit it
(public keys only; the app stays local-only until a key is there, and newer keys are learned
from `GET /v1/keys`). Then write the settings:

```bash
cp env.example .env && chmod 600 .env
openssl rand -hex 32   # ACCOUNTS_PEPPER
openssl rand -hex 24   # POSTGRES_PASSWORD
openssl rand -hex 32   # RESTIC_PASSWORD
nano .env              # fill in every value; ACCOUNTS_DOMAIN=accounts.ariv24.com
```

**Back up the secrets now** (section 7), before anyone gets a number. Then put the three
certificate files in `certs/` (section 2) and start:

```bash
docker compose up -d --build
docker compose ps                     # app and db "healthy", caddy and jobs "Up"
docker compose logs app               # migrations, then nothing
```

`app` runs `migrate` every time it starts; `manage.py check` refuses to start without the
pepper, signing keys and Turnstile keys. Check it from outside, through Cloudflare:

```bash
curl https://accounts.ariv24.com/healthz        # ok
curl https://accounts.ariv24.com/v1/keys        # the public key you just made
curl -m 5 --resolve accounts.ariv24.com:443:VPS_ADDRESS https://accounts.ariv24.com/healthz
# ^ must fail: straight to the VPS, no Cloudflare
```

Then the firewall for port 443 and the nightly backup:

```bash
cp host/orvel-accounts-*.service host/orvel-accounts-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now orvel-accounts-firewall.service orvel-accounts-firewall.timer
systemctl enable --now orvel-accounts-backup.timer
iptables -S ORVEL-CLOUDFLARE | head    # Cloudflare's ranges, then DROP
```

The units expect the code in `/opt/orvel-accounts/accounts_server`; change their paths if it
lives elsewhere. Run the first backup and a restore check by hand (section 4). `restore.sh` needs `column`
(`apt install bsdextrautils` on a minimal Debian).

## 4. Backups and restores

`backup.sh` runs nightly at 03:30 UTC (`orvel-accounts-backup.timer`):

1. `pg_dump` of the database (custom format) straight into restic, encrypted with
   `RESTIC_PASSWORD`, stored in R2. Nothing is written to the VPS disk.
2. Keeps 14 daily, 8 weekly and 12 monthly snapshots (`restic forget --prune`).
3. Reads back 10% of the repository (`restic check --read-data-subset=10%`).
4. Pings `BACKUP_PING_URL`, so a missed or failed backup raises an alert (section 6).

It makes the restic repository on first use. By hand: `./backup.sh`; see snapshots with
`docker compose run --rm restic snapshots`; the timer's output is in
`journalctl -u orvel-accounts-backup`.

The backups hold only what the database holds: HMACs of numbers, roles, device public keys,
encrypted labels. They are useless without the pepper and signing keys, which are not in them
(section 7).

### Restore check (monthly, and after any change here)

```bash
cd /opt/orvel-accounts/accounts_server/deploy
./restore.sh --check            # or: ./restore.sh --check SNAPSHOT_ID
```

Restores the latest snapshot into a scratch database `accounts_restore` next to the live one,
prints its row counts beside the live database's, and drops it. The live server keeps running.

### Restoring the live database

When the database is damaged or a bad change must be undone:

```bash
./restore.sh --live [SNAPSHOT_ID]   # asks for "yes"
```

It stops `app` and `jobs`, replaces the `accounts` database with the snapshot, and starts them
again. Anything made after the snapshot is lost: those businesses' numbers stop working and
devices enrolled since must enrol again.

### A new VPS (the old one is gone)

1. Set up the host (section 1) and Docker; copy the code to `/opt/orvel-accounts`.
2. Restore `deploy/.env` **from your secret backup** (section 7): the same pepper and signing
   keys, the same `RESTIC_*` values. New ones would make every number and token useless.
3. Get the Cloudflare certificate files again (a new Origin CA certificate is fine).
4. `docker compose up -d --build` (starts with an empty database), then
   `./restore.sh --live`, then the outside checks from section 3.
5. Point the DNS record at the new address; install the systemd units.

### Tested

Tried locally on 2026-12-05 with the stack below (`compose.local.yml` keeps the restic
repository in `deploy/local/`): a backup, `--check` (row counts matched), `--live` after adding
a business (the business made after the backup was gone, a number from before it still enrolled
a device), and the new-VPS case (`docker compose down -v`, `up`, `--live`: everything back).

## 5. Updating

```bash
cd /opt/orvel-accounts && git pull          # or rsync the new accounts_server/
cd accounts_server/deploy
./backup.sh
docker compose pull db caddy                # new Postgres 16.x / Caddy images if the tags moved
docker compose build --pull app && docker compose up -d
docker compose ps && curl https://accounts.ariv24.com/healthz
```

Migrations run when `app` starts. The `/v1/` API and the token format must stay compatible:
old app versions keep calling the server. Do this monthly even without code changes, for the
base images' security fixes. Changing a pinned image tag in `compose.yml` (Postgres stays on
16: a major version needs a dump and restore) is a reviewed change in the repo.

## 6. Monitoring and alerts

- **Uptime:** an external HTTP monitor (Better Stack, UptimeRobot or similar; free plans are
  enough) on `https://accounts.ariv24.com/healthz`, every 1–5 minutes, expecting `200` and
  `ok`, alerting by email and phone push. `/healthz` asks the database, and going through
  Cloudflare it checks DNS, TLS, the origin certificate and Caddy too. The monitor sees only
  this path.
- **Backups:** a dead-man's switch (healthchecks.io: period 1 day, grace 3 hours) whose ping
  URL goes in `BACKUP_PING_URL`. It alerts when a night's backup doesn't finish.
- **Containers:** `app` and `db` have health checks and restart by themselves; Caddy and the
  app's error logs are in `docker compose logs` (no visitor data in them).
- **Disk:** `df -h /` now and then; the database is small (kilobytes per business).
- **Status line on the website:** left for step 5 (the website step); it can use the uptime
  monitor's status page or badge.

## 7. Secrets and keys

| Secret | Where it lives | If lost | If leaked |
|---|---|---|---|
| `ACCOUNTS_PEPPER` | `.env` | **Every business and member number stops working, for good.** | Low risk alone (numbers have 95 random bits); with the database it still can't be reversed in practice. Can't be rotated. |
| `ACCOUNTS_SIGNING_KEYS` | `.env` | Apps can't verify new tokens unless they get a new key: every app must be updated and re-enrolled. | Anyone can mint tokens: add a new key, release an app that drops the old one. |
| `RESTIC_PASSWORD` | `.env` | The backups can't be read. | With the R2 token, the backups can be read (they're still useless without the pepper). `restic key add`, then `restic key remove` the old one. |
| `POSTGRES_PASSWORD` | `.env` | Reset it (`ALTER USER` inside the `db` container). | The database isn't published outside Docker; change it anyway. |
| R2 token, Turnstile secret | `.env` | Make new ones in Cloudflare. | Roll them in Cloudflare, update `.env`, `docker compose up -d`. |
| Origin key (`certs/origin.key`) | `certs/` | Make a new Origin CA certificate. | Revoke it in Cloudflare, make a new one. |

**Back up `.env` separately from the database backups, off the VPS**, the day it is made and
after every change:

1. In the owner's password manager: one entry "Orvel accounts server .env" with the whole file
   as a secure note.
2. An offline copy: the file encrypted with a passphrase (`age -p .env > accounts-env.age` or
   `gpg -c .env`) on a USB stick kept somewhere else, and the pepper and signing keys printed
   on paper in the same safe place. Check once a year that the copy still opens.

Not in R2 next to the database backups, not in email, not in the repository.

### Rotating the signing key

Once a year, or at once if it may have leaked:

```bash
docker run --rm orvel-accounts python manage.py make_signing_key
```

Add the new `k4.secret.…` to the **end** of `ACCOUNTS_SIGNING_KEYS` in `.env` (space between
keys), keep the old ones, back up `.env` again, and `docker compose up -d` (recreates `app` and
`jobs`). New tokens are signed with the new key; `GET /v1/keys` lists every key, each endorsed
by the one before, so apps that trust an older key learn the new one. Put the new public key in
the next app release (`core/account_keys/`). Remove an old key only if it leaked, and only
after an app release that no longer trusts it.

### Other rotations

- **Database password:** `docker compose exec db psql -U accounts -d accounts -c "ALTER USER accounts PASSWORD 'NEW'"`,
  put `NEW` in `.env`, `docker compose up -d`.
- **R2 token, Turnstile secret:** make the new one in Cloudflare, update `.env`,
  `docker compose up -d` (for R2, the next backup uses it), then delete the old one.
- **Cloudflare's origin-pull CA:** Cloudflare announces changes to the zone-wide certificate
  ahead of time; replace `certs/origin-pull-ca.pem` (both old and new in the file during the
  change) and `docker compose restart caddy`.

## Trying it locally

Docker Desktop is enough. From `accounts_server/deploy/`:

```bash
docker build -f Dockerfile -t orvel-accounts:latest ..
cat > .env <<EOF
ACCOUNTS_DOMAIN=localhost
ACCOUNTS_HTTPS_PORT=127.0.0.1:8443
ACCOUNTS_PEPPER=$(openssl rand -hex 32)
ACCOUNTS_SIGNING_KEYS="$(docker run --rm orvel-accounts python manage.py make_signing_key | head -1)"
POSTGRES_PASSWORD=$(openssl rand -hex 24)
ACCOUNTS_TURNSTILE_REQUIRED=0
RESTIC_PASSWORD=$(openssl rand -hex 32)
EOF
./test-certs.sh          # stand-ins for Cloudflare's certificates, in certs/
docker compose up -d --build
./smoke-test.sh          # /healthz, /v1/keys, /v1/challenge with the client certificate; refused without
export COMPOSE_FILE=compose.yml:compose.local.yml   # backups to deploy/local/ instead of R2
mkdir -p local/restic-repo && ./backup.sh && ./restore.sh --check
docker compose down -v   # when done
```

`.env`, `certs/` and `local/` are ignored by git. CI builds the image on every pull request
(the `accounts-server-image` job in `.github/workflows/ci.yml`).
