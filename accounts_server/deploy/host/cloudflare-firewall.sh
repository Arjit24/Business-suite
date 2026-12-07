#!/usr/bin/env bash
# Let only Cloudflare's addresses reach the accounts server's port on this VPS.
#
# Docker's published ports skip ufw, so this filters them in Docker's own DOCKER-USER chain:
# new connections arriving on the public interface for the port must come from Cloudflare's
# published ranges (https://www.cloudflare.com/ips/). Everything else on that port is dropped
# before TLS starts. Caddy's client-certificate check (Authenticated Origin Pulls) is the real gate;
# this only keeps scanners away from it. Outgoing connections (Turnstile, R2) are untouched.
#
# The port is ORVEL_ACCOUNTS_PORT (default 443): the host port Caddy publishes, as in
# ACCOUNTS_HTTPS_PORT. On a VPS shared with sites that visitors reach directly, the accounts
# server gets its own port (8443) so this never touches theirs (docs/ACCOUNTS_SERVER.md,
# "Sharing a VPS").
#
# Run as root after Docker starts; orvel-accounts-firewall.service does, at boot and weekly.
set -euo pipefail

port="${ORVEL_ACCOUNTS_PORT:-443}"
[[ "${port}" =~ ^[0-9]+$ ]] || { echo "ORVEL_ACCOUNTS_PORT must be a port number." >&2; exit 1; }

iface="${1:-$(ip route show default | awk '{print $5; exit}')}"
[ -n "${iface}" ] || { echo "No default interface found; pass it as the first argument." >&2; exit 1; }

apply() {
    local tool="$1" url="$2" ranges
    if ! "${tool}" -n -L DOCKER-USER >/dev/null 2>&1; then
        echo "${tool}: no DOCKER-USER chain (is Docker running?); skipped." >&2
        return 0
    fi
    ranges="$(curl -fsS -m 20 --retry 3 "${url}")"
    [ -n "${ranges}" ] || { echo "${tool}: empty list from ${url}" >&2; return 1; }

    "${tool}" -N ORVEL-CLOUDFLARE 2>/dev/null || "${tool}" -F ORVEL-CLOUDFLARE
    for range in ${ranges}; do
        "${tool}" -A ORVEL-CLOUDFLARE -s "${range}" -j RETURN
    done
    "${tool}" -A ORVEL-CLOUDFLARE -j DROP

    local hook=(-i "${iface}" -p tcp -m conntrack --ctorigdstport "${port}" --ctdir ORIGINAL
        -j ORVEL-CLOUDFLARE)
    "${tool}" -C DOCKER-USER "${hook[@]}" 2>/dev/null || "${tool}" -I DOCKER-USER "${hook[@]}"
    echo "${tool}: port ${port} on ${iface} open to $(wc -w <<<"${ranges}") Cloudflare ranges only."
}

apply iptables https://www.cloudflare.com/ips-v4
apply ip6tables https://www.cloudflare.com/ips-v6
