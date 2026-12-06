#!/usr/bin/env bash
# LOCAL TESTING ONLY: stand-ins for Cloudflare's certificates, so the real Caddyfile can run on
# a laptop. Writes certs/ (ignored by git):
#   origin.pem, origin.key          a self-signed server certificate for localhost
#   origin-pull-ca.pem              a throwaway CA standing in for Cloudflare's origin-pull CA
#   client.pem, client.key          a client certificate from that CA, standing in for Cloudflare
# Then: ./smoke-test.sh. On the VPS, certs/ holds Cloudflare's real files instead
# (docs/ACCOUNTS_SERVER.md); this script refuses to overwrite an existing certs/.
set -euo pipefail
cd "$(dirname "$0")"
if [ -e certs/origin.pem ]; then
    echo "certs/ already has certificates; not touching them." >&2
    exit 1
fi
mkdir -p certs
cd certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
    -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost" \
    -keyout origin.key -out origin.pem 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
    -subj "/CN=Local stand-in for Cloudflare origin pull CA" \
    -keyout origin-pull-ca.key -out origin-pull-ca.pem 2>/dev/null
openssl req -newkey rsa:2048 -nodes \
    -subj "/CN=Local stand-in for Cloudflare" -keyout client.key -out client.csr 2>/dev/null
printf 'extendedKeyUsage=clientAuth\n' >client.ext
openssl x509 -req -in client.csr -CA origin-pull-ca.pem -CAkey origin-pull-ca.key \
    -CAcreateserial -days 30 -extfile client.ext -out client.pem 2>/dev/null
rm -f client.csr client.ext origin-pull-ca.srl
chmod 644 ./*.pem ./*.key  # Caddy runs as another user in its container; local only
echo "Test certificates in $(pwd)."
