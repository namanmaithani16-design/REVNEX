#!/usr/bin/env bash
# Checks the security headers the frontend nginx container sends.
#
#   bash infrastructure/check-security-headers.sh [BASE_URL]   (default http://127.0.0.1:3000)
#
# Needs the running stack (frontend + backend). Read-only: only GET requests,
# nothing is created or changed. For every checked response, each security
# header must appear EXACTLY ONCE with the expected value (pages, assets, the
# favicon, API answers and error responses alike). Also checks caching:
# exactly one long-lived Cache-Control on assets, none on a missing asset.
# Exits 1 if any check fails.
set -euo pipefail

BASE="${1:-http://127.0.0.1:3000}"
BASE="${BASE%/}"

# Must match frontend/security-headers.conf exactly.
EXPECTED=(
  "content-security-policy|default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
  "x-content-type-options|nosniff"
  "x-frame-options|DENY"
  "referrer-policy|strict-origin-when-cross-origin"
  "permissions-policy|camera=(), microphone=(), geolocation=(), payment=(), usb=()"
  "cross-origin-opener-policy|same-origin"
  "cross-origin-resource-policy|same-origin"
)
ASSET_CACHE="public, max-age=31536000, immutable"

failures=0
fail() { echo "  FAIL: $*"; failures=$((failures + 1)); }

# Response headers of a GET, lower-cased names, CR removed: "name: value".
fetch_headers() {
  curl --silent --show-error --max-time 15 --output /dev/null --dump-header - "$1" \
    | tr -d '\r' \
    | awk '/^HTTP\//{status=$2; next} /:/{i=index($0,":"); printf "%s:%s\n", tolower(substr($0,1,i-1)), substr($0,i+1)} END{print "status: " status}'
}

# All values of one header (one per line, leading space removed).
values_of() { grep "^$2:" <<<"$1" | sed "s/^$2: *//" || true; }

check_exactly_once() { # headers name expected-value
  local vals count
  vals="$(values_of "$1" "$2")"
  count="$(grep -c . <<<"$vals" || true)"
  if [ "$count" != "1" ]; then
    fail "$2 appears $count times (expected exactly 1)"
  elif [ "$vals" != "$3" ]; then
    fail "$2 is '$vals' (expected '$3')"
  fi
}

check_url() { # path expected-status cache-rule
  local path="$1" want="$2" cache="$3" h status
  echo "$path"
  h="$(fetch_headers "$BASE$path")"
  status="$(values_of "$h" status)"
  [ "$status" = "$want" ] || fail "status $status (expected $want)"
  for entry in "${EXPECTED[@]}"; do
    check_exactly_once "$h" "${entry%%|*}" "${entry#*|}"
  done
  # server_tokens off: "nginx" without a version, once.
  check_exactly_once "$h" server "nginx"
  case "$cache" in
    asset) check_exactly_once "$h" cache-control "$ASSET_CACHE"
           [ -z "$(values_of "$h" expires)" ] || fail "unexpected Expires header" ;;
    page)  check_exactly_once "$h" cache-control "no-cache" ;;
    none)  [ -z "$(values_of "$h" cache-control)" ] || fail "unexpected Cache-Control: $(values_of "$h" cache-control)" ;;
    any)   ;;
  esac
}

# A real fingerprinted asset, taken from the served index.html.
asset="$(curl --silent --show-error --fail --max-time 15 "$BASE/" | grep -o '/assets/[^"]*\.js' | head -n 1 || true)"
if [ -z "$asset" ]; then
  echo "FAIL: no /assets/*.js reference found in $BASE/"
  exit 1
fi

echo "Checking security headers on $BASE"
check_url "/"                                200 page
check_url "/companies/check-headers"         200 page   # SPA route -> index.html
check_url "$asset"                           200 asset
check_url "/assets/does-not-exist.js"        404 none   # never cached for a year
check_url "/favicon.svg"                     200 page
check_url "/api/v1/health"                   200 any
check_url "/api/v1/auth/me"                  401 any    # no token
check_url "/api/v1/does-not-exist"           404 any
check_url "/api/v1/auth/login"               405 any    # token endpoints' own location (GET is refused)

if [ "$failures" -ne 0 ]; then
  echo "$failures security-header check(s) failed."
  exit 1
fi
echo "All security-header checks passed."
