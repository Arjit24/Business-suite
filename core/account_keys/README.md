# Orvel accounts: public keys

Public keys of the accounts server (`accounts_server/`), used to check sign-in
tokens offline (`core.account_tokens`). One file per key: `<key id>.pub`, holding
one line, the raw 32-byte Ed25519 public key in base64url without padding.

Only public keys go here. The private halves live on the server only.

Newer keys are learned from `GET /v1/keys` when each is signed by a key that is
already trusted, so a key here only needs replacing if the whole chain is lost.

While this folder holds no key, the app runs local-only (no account checks),
whatever `SUITE_ACCOUNTS_URL` says: the production key is added here when the
server is first deployed (Phase 8 step 2). A self-hosted server's keys go in the
folder named by `SUITE_ACCOUNTS_KEYS` instead.
