# Running Business Suite on a server

For a NAS, a VPS, a Raspberry Pi or any computer that runs Docker.

## With Postgres (recommended for a team)

```bash
docker compose -f docker/compose.yml up -d --build
```

Open <http://localhost:8000/> and follow the setup wizard. `SUITE_PORT=8080` before the command uses another port.

Before real use, change `POSTGRES_PASSWORD` and the password in `DATABASE_URL` (they must match), and set `SUITE_ALLOWED_HOSTS` and `SUITE_CSRF_TRUSTED_ORIGINS` to the address people will use.

## On its own, with SQLite

```bash
docker build -f docker/Dockerfile -t business-suite .
docker run -d -p 8000:8000 -v suite-data:/data \
  -e SUITE_ALLOWED_HOSTS=localhost -e SUITE_SECURE_COOKIES=0 business-suite
```

## HTTPS

Put a reverse proxy in front that gets a certificate, and tell the app it's there. With [Caddy](https://caddyserver.com/), a `Caddyfile` of

```
suite.example.com {
    reverse_proxy app:8000
}
```

and in the app's environment

```yaml
SUITE_ALLOWED_HOSTS: suite.example.com
SUITE_CSRF_TRUSTED_ORIGINS: https://suite.example.com
SUITE_BEHIND_PROXY: "1"
```

(remove `SUITE_SECURE_COOKIES: "0"`). Don't publish the app's own port to the internet then; only the proxy should reach it.

## Data and backups

Everything except the Postgres database lives in the `/data` volume: secret key, uploaded pictures, backups (and the database, with SQLite).

- **Owners** can download a backup at any time from *Backup and export* in the app.
- **On a schedule**: `docker compose -f docker/compose.yml exec app python manage.py backup --if-due` from cron saves one into `/data/backups` once a day, keeping the newest seven. Copy that folder off the server.
- **Postgres** itself: also take regular `pg_dump` backups of the `db` service.
- **Daily jobs** (recurring invoices, payment and follow-up reminders): run `docker compose -f docker/compose.yml exec app python manage.py daily` from cron each morning. It does nothing if it already ran that day.
- **Updates**: pull the new code, then `docker compose … up -d --build`. With SQLite, the app copies the database into `/data/backups` before applying changes.

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | Postgres connection string; without it, SQLite in `/data` |
| `SUITE_ALLOWED_HOSTS` | Comma-separated host names people use |
| `SUITE_CSRF_TRUSTED_ORIGINS` | Comma-separated origins, e.g. `https://suite.example.com` |
| `SUITE_SECURE_COOKIES` | `0` for plain HTTP (testing only) |
| `SUITE_BEHIND_PROXY` | `1` behind an HTTPS reverse proxy |
| `SUITE_TRUSTED_PROXY` | The proxy's address, if not `*` |
| `PORT`, `SUITE_THREADS` | Port inside the container (8000), worker threads (8) |
