#!/usr/bin/env bash
# LOCAL TESTING ONLY: check the stack through Caddy with the stand-in certificates from
# test-certs.sh. Usage: ./smoke-test.sh [https://localhost:8443]
set -euo pipefail
cd "$(dirname "$0")"
base="${1:-https://localhost:8443}"
with_cert=(--cacert certs/origin.pem --cert certs/client.pem --key certs/client.key)
fail() { echo "FAIL: $*" >&2; exit 1; }

curl -fsS "${with_cert[@]}" "${base}/healthz" | grep -qx ok || fail "/healthz"
curl -fsS "${with_cert[@]}" "${base}/v1/keys" | grep -q '"current": *"k4.pid.' || fail "/v1/keys"
curl -fsS "${with_cert[@]}" "${base}/v1/challenge" | grep -q '"nonce"' || fail "/v1/challenge"
status="$(curl -sS -o /dev/null -w '%{http_code}' "${with_cert[@]}" "${base}/v1/nope")"
[ "${status}" = 404 ] || fail "unknown path gave ${status}"
headers="$(curl -sS -D - -o /dev/null "${with_cert[@]}" "${base}/healthz")"
grep -qi '^strict-transport-security:' <<<"${headers}" || fail "no HSTS header"
grep -qi '^server:' <<<"${headers}" && fail "Server header not removed"

# Without Cloudflare's client certificate the TLS handshake must fail.
if curl -sS -o /dev/null --cacert certs/origin.pem "${base}/healthz" 2>/dev/null; then
    fail "answered a client without the origin-pull certificate"
fi
echo "Smoke test passed: ${base} answers Cloudflare only."
