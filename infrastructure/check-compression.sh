#!/usr/bin/env bash
# Checks the gzip compression of the frontend nginx container.
#
#   bash infrastructure/check-compression.sh [BASE_URL]   (default http://127.0.0.1:3000)
#
# Run from the repository root with the stack up. By default it is READ-ONLY:
# GET requests, plus reading the running nginx configuration with
# `docker compose exec -T frontend nginx -T` (set SKIP_NGINX_CONFIG_CHECK=1 to
# skip that part).
#
# REVNEX_CHECK_AUTH_WRITES=1 also checks the token-issuing endpoints for real:
# it REGISTERS A NEW USER (and organization), signs in, refreshes and calls
# /auth/me. Use it only on a throwaway stack (CI), never on a database with
# real data. Tokens and the password are never printed.
#
# Checks: HTML, JS, CSS, SVG and eligible API JSON are gzip-compressed when
# asked for; the decompressed bytes equal the original; clients without gzip
# get the original; "Vary: Accept-Encoding" exactly once; caching and ETags
# unchanged; tiny responses and the token responses are never compressed;
# CORS is preserved; gzip_types lists only text types. Exits 1 on any failure.
set -euo pipefail

BASE="${1:-http://127.0.0.1:3000}"
BASE="${BASE%/}"
ORIGIN="${CHECK_ORIGIN:-http://localhost:3000}"   # an origin in CORS_ORIGINS
ASSET_CACHE="public, max-age=31536000, immutable"
MIN_LENGTH=256                                    # gzip_min_length in nginx.conf
ALLOWED_TYPES="application/javascript application/json image/svg+xml text/css text/javascript"
FORBIDDEN_TYPES="image/png image/jpeg image/gif image/webp image/avif image/x-icon font/woff font/woff2 application/font-woff application/zip application/gzip application/x-gzip application/pdf application/octet-stream application/wasm"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
failures=0
fail() { echo "  FAIL: $*"; failures=$((failures + 1)); }

# get NAME PATH [curl args...]: headers to $TMP/NAME.h ("name: value", names
# lower-cased, plus "status: NNN"), raw (undecoded) body to $TMP/NAME.b.
get() {
  local name=$1 path=$2
  shift 2
  curl --silent --show-error --max-time 15 --dump-header "$TMP/$name.raw" \
    --output "$TMP/$name.b" "$@" "$BASE$path"
  tr -d '\r' <"$TMP/$name.raw" | awk '
    /^HTTP\// { print "status: " $2; next }
    /:/ { i = index($0, ":"); printf "%s:%s\n", tolower(substr($0, 1, i - 1)), substr($0, i + 1) }
  ' >"$TMP/$name.h"
}
hv() { grep "^$2:" "$TMP/$1.h" | sed "s/^$2: *//" || true; }     # all values of a header
hcount() { grep -c "^$2:" "$TMP/$1.h" || true; }                   # number of header lines
size_of() { wc -c <"$TMP/$1.b" | tr -d ' '; }
vary_count() { # how often token $2 appears across all Vary headers of response $1
  hv "$1" vary | tr ',' '\n' | sed 's/^ *//; s/ *$//' | grep -ci "^$2\$" || true
}

expect_status() { [ "$(hv "$1" status)" = "$2" ] || fail "$3: status $(hv "$1" status) (expected $2)"; }
expect_gzip() {
  if [ "$(hcount "$1" content-encoding)" != 1 ] || [ "$(hv "$1" content-encoding)" != gzip ]; then
    fail "$2: not gzip-compressed (Content-Encoding: '$(hv "$1" content-encoding)')"
  elif ! gzip -t "$TMP/$1.b" 2>/dev/null; then
    fail "$2: body is not valid gzip"
  fi
  [ "$(vary_count "$1" accept-encoding)" = 1 ] ||
    fail "$2: Vary has Accept-Encoding $(vary_count "$1" accept-encoding) times (expected 1)"
}
expect_plain() {
  [ "$(hcount "$1" content-encoding)" = 0 ] || fail "$2: compressed (Content-Encoding: $(hv "$1" content-encoding))"
}
same_content() { # decompressed body of $1 equals body of $2
  if ! gzip -dc "$TMP/$1.b" 2>/dev/null | cmp -s - "$TMP/$2.b"; then
    fail "$3: decompressed body differs from the uncompressed response"
  fi
}

echo "Checking gzip compression on $BASE"

# --- Static files: compressed, identical content, caching and ETags unchanged.
get index /
asset_js="$(grep -o '/assets/[^"]*\.js' "$TMP/index.b" | head -n 1 || true)"
asset_css="$(grep -o '/assets/[^"]*\.css' "$TMP/index.b" | head -n 1 || true)"
if [ -z "$asset_js" ] || [ -z "$asset_css" ]; then
  echo "FAIL: no /assets/*.js or /assets/*.css reference in $BASE/"
  exit 1
fi

check_static() { # label path expected-cache-control
  local label=$1 path=$2 cache=$3 etag n
  echo "$path ($label)"
  get gz "$path" -H 'Accept-Encoding: gzip'
  get plain "$path"
  get ident "$path" -H 'Accept-Encoding: identity'
  expect_status gz 200 "$label"
  expect_gzip gz "$label"
  same_content gz plain "$label"
  expect_plain plain "$label without Accept-Encoding"
  expect_plain ident "$label with Accept-Encoding: identity"
  [ "$(hv plain content-length)" = "$(size_of plain)" ] ||
    fail "$label: uncompressed Content-Length '$(hv plain content-length)' is not the full size $(size_of plain)"
  [ "$(vary_count plain accept-encoding)" = 1 ] ||
    fail "$label: Vary: Accept-Encoding missing on the uncompressed response"
  for n in gz plain; do
    if [ "$(hcount "$n" cache-control)" != 1 ] || [ "$(hv "$n" cache-control)" != "$cache" ]; then
      fail "$label ($n): Cache-Control '$(hv "$n" cache-control)' (expected '$cache')"
    fi
    [ "$(hcount "$n" expires)" = 0 ] || fail "$label ($n): unexpected Expires header"
  done
  etag="$(hv gz etag)"
  [ "$etag" = "W/$(hv plain etag)" ] ||
    fail "$label: compressed ETag '$etag' is not the weak form of '$(hv plain etag)'"
  get reval "$path" -H 'Accept-Encoding: gzip' -H "If-None-Match: $etag"
  expect_status reval 304 "$label revalidation with the compressed ETag"
}

check_static "HTML" "/" "no-cache"
check_static "HTML, SPA route" "/companies/check-gzip" "no-cache"
check_static "JavaScript" "$asset_js" "$ASSET_CACHE"
check_static "CSS" "$asset_css" "$ASSET_CACHE"
check_static "SVG" "/favicon.svg" "no-cache"

# --- Missing asset: not compressed (too small) and still never cached.
echo "/assets/does-not-exist.js (404)"
get missing /assets/does-not-exist.js -H 'Accept-Encoding: gzip'
expect_status missing 404 "missing asset"
expect_plain missing "missing asset"
[ "$(hcount missing cache-control)" = 0 ] || fail "missing asset: unexpected Cache-Control"

# --- Small API answers: below gzip_min_length, so not compressed; the
# backend's Vary: Origin and CORS headers pass through unchanged.
for path in /api/v1/health /api/v1/does-not-exist; do
  echo "$path (small JSON)"
  get api "$path" -H 'Accept-Encoding: gzip' -H "Origin: $ORIGIN"
  expect_plain api "$path"
  [ "$(size_of api)" -lt "$MIN_LENGTH" ] || fail "$path: $(size_of api) bytes, expected a response below $MIN_LENGTH"
  [ "$(vary_count api origin)" = 1 ] || fail "$path: Vary: Origin missing or repeated"
  [ "$(hcount api access-control-allow-origin)" = 1 ] && [ "$(hv api access-control-allow-origin)" = "$ORIGIN" ] ||
    fail "$path: Access-Control-Allow-Origin '$(hv api access-control-allow-origin)' (expected '$ORIGIN')"
done

# --- The running configuration: only text types are compressed.
if [ "${SKIP_NGINX_CONFIG_CHECK:-0}" != 1 ]; then
  echo "nginx -T: gzip_types"
  if conf="$(docker compose exec -T frontend nginx -T 2>/dev/null)"; then
    lines="$(grep -cE '^[[:space:]]*gzip_types[[:space:]]' <<<"$conf" || true)"
    types="$(grep -E '^[[:space:]]*gzip_types[[:space:]]' <<<"$conf" | sed -E 's/^[[:space:]]*gzip_types[[:space:]]+//; s/;.*//' |
      tr -s ' \t' '\n' | sed '/^$/d' | sort | tr '\n' ' ' | sed 's/ $//')"
    [ "$lines" = 1 ] || fail "gzip_types appears $lines times (expected 1)"
    [ "$types" = "$ALLOWED_TYPES" ] || fail "gzip_types is '$types' (expected '$ALLOWED_TYPES')"
    for t in $FORBIDDEN_TYPES; do
      if grep -qw -- "$t" <<<"$types"; then fail "gzip_types includes already-compressed or binary type $t"; fi
    done
    grep -qE '^[[:space:]]*gzip_min_length[[:space:]]+'"$MIN_LENGTH"';' <<<"$conf" ||
      fail "gzip_min_length is not $MIN_LENGTH"
  else
    fail "could not read the configuration with 'docker compose exec -T frontend nginx -T'"
  fi
fi

# --- Token-issuing endpoints (opt-in: creates a user).
if [ "${REVNEX_CHECK_AUTH_WRITES:-0}" = 1 ]; then
  email="gzip-check-$(date +%s)-$RANDOM@example.com"
  password="gzip check passphrase $RANDOM$RANDOM"
  jar="$TMP/cookies"

  check_token_response() { # name label expected-status
    local size
    expect_status "$1" "$3" "$2"
    expect_plain "$1" "$2 (token response)"
    [ "$(vary_count "$1" accept-encoding)" = 0 ] || fail "$2: Vary: Accept-Encoding on an uncompressed token response"
    grep -q '"access_token":"' "$TMP/$1.b" || fail "$2: no access_token in the body"
    size="$(size_of "$1")"
    [ "$size" -ge "$MIN_LENGTH" ] || fail "$2: body is only $size bytes, so it proves nothing about the exclusion"
    [ "$(hv "$1" cache-control)" = "no-store" ] || fail "$2: Cache-Control '$(hv "$1" cache-control)' (expected no-store)"
    hv "$1" set-cookie | grep -q '^revnex_refresh=' || fail "$2: no refresh cookie"
    [ "$(hcount "$1" content-security-policy)" = 1 ] && [ "$(hv "$1" x-frame-options)" = DENY ] ||
      fail "$2: security headers missing"
  }

  echo "POST /api/v1/auth/register (new throwaway user)"
  get register /api/v1/auth/register -H 'Accept-Encoding: gzip' -H 'Content-Type: application/json' -c "$jar" \
    --data "{\"email\":\"$email\",\"password\":\"$password\",\"first_name\":\"Gzip\",\"last_name\":\"Check\",\"organization_name\":\"Gzip Check Org\"}"
  check_token_response register "POST /api/v1/auth/register" 201

  echo "POST /api/v1/auth/login"
  get login /api/v1/auth/login -H 'Accept-Encoding: gzip' -H 'Content-Type: application/json' -b "$jar" -c "$jar" \
    --data "{\"email\":\"$email\",\"password\":\"$password\"}"
  check_token_response login "POST /api/v1/auth/login" 200

  echo "POST /api/v1/auth/refresh"
  get refresh /api/v1/auth/refresh -X POST -H 'Accept-Encoding: gzip' -H 'X-Requested-With: revnex-web' \
    -H "Origin: $ORIGIN" -b "$jar" -c "$jar"
  check_token_response refresh "POST /api/v1/auth/refresh" 200
  [ "$(hv refresh access-control-allow-origin)" = "$ORIGIN" ] || fail "refresh: CORS header missing"

  echo "GET /api/v1/auth/me (signed in, eligible JSON)"
  token="$(sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p' "$TMP/refresh.b")"
  get me_gz /api/v1/auth/me -H 'Accept-Encoding: gzip' -H "Authorization: Bearer $token" -H "Origin: $ORIGIN"
  get me_plain /api/v1/auth/me -H "Authorization: Bearer $token"
  expect_status me_gz 200 "/auth/me"
  [ "$(size_of me_plain)" -ge "$MIN_LENGTH" ] || fail "/auth/me: only $(size_of me_plain) bytes, below gzip_min_length"
  expect_gzip me_gz "/auth/me"
  same_content me_gz me_plain "/auth/me"
  expect_plain me_plain "/auth/me without Accept-Encoding"
  [ "$(vary_count me_gz origin)" = 1 ] || fail "/auth/me: Vary: Origin missing or repeated"
  [ "$(hv me_gz access-control-allow-origin)" = "$ORIGIN" ] || fail "/auth/me: CORS header missing"
  unset token password
fi

if [ "$failures" -ne 0 ]; then
  echo "$failures compression check(s) failed."
  exit 1
fi
echo "All compression checks passed."
