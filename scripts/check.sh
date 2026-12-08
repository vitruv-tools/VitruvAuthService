#!/usr/bin/env bash
# Starts the local stack from scratch, checks it with tests/smoke_test.py, applies the realm a
# second time, and checks that this kept the users and the identity providers set up by hand.
#
#   scripts/check.sh           leaves the stack running afterwards
#   scripts/check.sh --down    removes the stack and its data afterwards (CI does this)
#
# Needs Docker with Compose v2 and Python 3. Uses .env if there is one, .env.example otherwise.
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ ! -f .env ]]; then
  cp .env.example .env
fi

compose=(docker compose -f compose.yaml -f compose.local.yaml)
keycloak_url="${KEYCLOAK_URL:-http://localhost:7668}"
down_afterwards="${1:-}"

on_exit() {
  status=$?
  if [[ $status -ne 0 ]]; then
    echo "--- keycloak-config logs ---"
    "${compose[@]}" logs --no-color keycloak-config | tail -n 80 || true
    echo "--- keycloak logs ---"
    "${compose[@]}" logs --no-color keycloak | tail -n 80 || true
  fi
  if [[ "$down_afterwards" == "--down" ]]; then
    "${compose[@]}" down --volumes --remove-orphans
  fi
  exit "$status"
}
trap on_exit EXIT

"${compose[@]}" down --volumes --remove-orphans
"${compose[@]}" up -d --wait keycloak mailpit

# `up` starts keycloak-config once Keycloak is healthy; wait for it to apply the realm and exit.
"${compose[@]}" up --exit-code-from keycloak-config keycloak-config

echo
echo "=== First check ==="
KEYCLOAK_URL="$keycloak_url" python3 tests/smoke_test.py --prepare-reapply

echo
echo "=== Applying the realm again ==="
"${compose[@]}" run --rm keycloak-config

echo
echo "=== Check after applying the realm again ==="
KEYCLOAK_URL="$keycloak_url" python3 tests/smoke_test.py --after-reapply
