# Orvel accounts: public keys

Public keys of the accounts server (`accounts_server/`), used to check sign-in
tokens offline (`core.account_tokens`). One file per key, any name ending in
`.pub`, holding one line: the key as a PASERK string (`k4.public.…`), as the
server's `GET /v1/keys` lists it. The app names each key by its PASERK id
(`k4.pid.…`), computed from the key.

Only public keys go here. The private halves live on the server only.

Newer keys are learned from `GET /v1/keys` when each is endorsed by a key that is
already trusted, so a key here only needs replacing if the whole chain is lost.

`production.pub` is the key of Orvel's own server (`accounts.ariv24.com`), made
when it was first deployed (2026-12-06). With no key here or in
`SUITE_ACCOUNTS_KEYS`, the app runs local-only (no account checks), whatever
`SUITE_ACCOUNTS_URL` says. A self-hosted server's keys go in the
folder named by `SUITE_ACCOUNTS_KEYS` instead.
