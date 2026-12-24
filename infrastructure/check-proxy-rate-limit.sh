#!/usr/bin/env bash
# N7-01: checks that the auth rate limits see each REAL client behind the
# frontend nginx proxy, and that nobody can choose their own limit bucket with
# a forged X-Forwarded-For header.
#
#   bash infrastructure/check-proxy-rate-limit.sh     (run from the repository root)
#
# Needs the running `app` profile stack. NOT read-only: it sends failed
# sign-ins (unknown, random emails), which the backend writes to the audit log
# and counts in Redis. Use it only on a throwaway stack such as CI's.
#
# The clients are short-lived containers with FIXED addresses on the compose
# `proxy` network (requests from the host would all share the gateway address).
# They reuse the backend image only for its Python; they run no REVNEX code.
# Exits 1 if any check fails.
set -euo pipefail

NETWORK="${REVNEX_PROXY_NETWORK:-revnex_proxy}"
IMAGE="${REVNEX_CLIENT_IMAGE:-revnex-backend:local}"
NGINX_ADDRESS="172.30.250.10"  # must match x-proxy-address in infrastructure/docker-compose.yml
LIMIT="${AUTH_RATE_LIMIT_ATTEMPTS:-10}"  # the backend default; compose does not override it
VIA_NGINX="http://frontend:8080/api/v1/auth/login"
DIRECT="http://backend:8000/api/v1/auth/login"

failures=0
fail() { echo "  FAIL: $*"; failures=$((failures + 1)); }

# Sends COUNT failed sign-ins (a new random email each time, so only the IP
# bucket can trip) and prints the status codes. MODE: none | vary (a different
# forged X-Forwarded-For per request) | fixed:<value>.
CLIENT_PY='
import json, sys, urllib.error, urllib.request, uuid
url, count, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
codes = []
for i in range(count):
    body = json.dumps({"email": f"n7-{uuid.uuid4().hex[:12]}@example.com",
                       "password": "wrong password 123"}).encode()
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    if mode == "vary":
        request.add_header("X-Forwarded-For", f"198.51.100.{i + 1}")
    elif mode.startswith("fixed:"):
        request.add_header("X-Forwarded-For", mode[len("fixed:"):])
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            codes.append(response.status)
    except urllib.error.HTTPError as error:
        codes.append(error.code)
print(" ".join(str(code) for code in codes))
'

# client ADDRESS URL COUNT MODE
client() {
  docker run --rm --network "$NETWORK" --ip "$1" "$IMAGE" python -c "$CLIENT_PY" "$2" "$3" "$4"
}

# "401 401 ... 401" (LIMIT times) followed by "429".
expected_until_limited="$(printf '401 %.0s' $(seq 1 "$LIMIT"))429"

echo "== Trust boundary as deployed"
frontend_ip="$(docker inspect --format "{{(index .NetworkSettings.Networks \"$NETWORK\").IPAddress}}" \
  "$(docker compose --profile app ps -q frontend)")"
[ "$frontend_ip" = "$NGINX_ADDRESS" ] || fail "nginx is at '$frontend_ip', expected $NGINX_ADDRESS"
trusted="$(docker compose --profile app exec -T backend printenv FORWARDED_ALLOW_IPS || true)"
[ "$trusted" = "$NGINX_ADDRESS" ] || fail "backend trusts '$trusted', expected exactly $NGINX_ADDRESS"

echo "== Client A (172.30.250.21) through nginx is limited after $LIMIT attempts"
codes="$(client 172.30.250.21 "$VIA_NGINX" "$((LIMIT + 1))" none)"
[ "$codes" = "$expected_until_limited" ] || fail "client A got: $codes"

echo "== Client B (172.30.250.22) through nginx still has its own attempts"
codes="$(client 172.30.250.22 "$VIA_NGINX" 1 none)"
[ "$codes" = "401" ] || fail "client B got: $codes (shared bucket with client A?)"

echo "== Client A cannot escape its bucket with a forged X-Forwarded-For through nginx"
codes="$(client 172.30.250.21 "$VIA_NGINX" 1 fixed:198.51.100.77)"
[ "$codes" = "429" ] || fail "client A with a forged header got: $codes"

echo "== A direct caller (172.30.250.23 -> backend:8000) cannot choose its bucket"
codes="$(client 172.30.250.23 "$DIRECT" "$((LIMIT + 1))" vary)"
[ "$codes" = "$expected_until_limited" ] || fail "direct caller with forged headers got: $codes"

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed."
  exit 1
fi
echo "All proxy rate-limit checks passed."
