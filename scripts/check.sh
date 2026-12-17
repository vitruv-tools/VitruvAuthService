#!/usr/bin/env bash
# Checks the setup from scratch, in throwaway stacks of its own with the values of .env.example. It
# uses none of .env's values and never touches the stack that `docker compose up` starts (project
# vitruv-auth), so it can't remove a real Keycloak's data. It is for development and CI, not for a
# server.
#
#   scripts/check.sh           leaves the check stacks running afterwards (the local one on the
#                              ports 7668 and 8025)
#   scripts/check.sh --down    removes them and their data afterwards (CI does this)
#
# 1. Local overlay (project vitruv-auth-check): starts Keycloak and Mailpit, creates the demo user,
#    runs tests/smoke_test.py, applies the realm a second time and checks that this kept a user and
#    an identity provider created by hand.
# 2. Production overlay (project vitruv-auth-check-production): Keycloak in `start` mode on a
#    network standing in for the application stack's, nothing published on the host. Runs the smoke
#    test from a container on that network, which also checks that there is no demo user. There is no reverse proxy, so Keycloak's public URL is
#    its internal one (http://keycloak:8081); the checks also reach it under its container name, as
#    a service would under another address.
#
# Needs Docker with Compose v2 and Python 3.
set -euo pipefail

cd "$(dirname "$0")/.."

down_afterwards="${1:-}"
apps_network=vitruv-auth-check-apps
local_url=http://localhost:7668
production_url=http://keycloak:8081
# Git Bash on Windows hands Docker a path it understands only in its Windows form.
repo_dir="$(pwd -W 2>/dev/null || pwd)"

if [[ -f .env ]] && grep -q '^KEYCLOAK_HOSTNAME=https://' .env; then
  echo "This looks like a server (.env has an https KEYCLOAK_HOSTNAME). Don't run the check here:"
  echo "it is for development and CI. Check a server with the smoke test, see the README."
  exit 1
fi
if [[ -n "$(docker ps -q --filter label=com.docker.compose.project=vitruv-auth)" ]]; then
  echo "The stack vitruv-auth is running here. If it is your local one, stop it first, as it uses"
  echo "the ports the check needs (7668 and 8025); its data stays:"
  echo "  docker compose -f compose.yaml -f compose.local.yaml stop"
  echo "On a server, don't run the check: it is for development and CI."
  exit 1
fi

# The network that stands in for the application stack's network in the production check.
docker network inspect "$apps_network" >/dev/null 2>&1 || docker network create "$apps_network" >/dev/null
apps_subnets="$(docker network inspect "$apps_network" \
  --format '{{range $i, $c := .IPAM.Config}}{{if $i}},{{end}}{{$c.Subnet}}{{end}}')"

# Environment variables take precedence over the env file in Compose.
local_compose=(env KEYCLOAK_HOSTNAME="$local_url"
  docker compose -p vitruv-auth-check --env-file .env.example
  -f compose.yaml -f compose.local.yaml)
production_compose=(env KEYCLOAK_HOSTNAME="$production_url" APPS_NETWORK="$apps_network"
  KEYCLOAK_PROXY_TRUSTED_ADDRESSES="$apps_subnets"
  docker compose -p vitruv-auth-check-production --env-file .env.example
  -f compose.yaml -f compose.production.yaml)

current=("${local_compose[@]}")
on_exit() {
  status=$?
  if [[ $status -ne 0 ]]; then
    echo "--- keycloak-config logs ---"
    "${current[@]}" logs --no-color keycloak-config | tail -n 80 || true
    echo "--- keycloak logs ---"
    "${current[@]}" logs --no-color keycloak | tail -n 80 || true
  fi
  if [[ "$down_afterwards" == "--down" ]]; then
    "${local_compose[@]}" down --volumes --remove-orphans || true
    "${production_compose[@]}" down --volumes --remove-orphans || true
    docker network rm "$apps_network" >/dev/null 2>&1 || true
  fi
  exit "$status"
}
trap on_exit EXIT

echo "=== Local overlay ==="
"${local_compose[@]}" down --volumes --remove-orphans
"${local_compose[@]}" up -d --wait keycloak mailpit
# `up` starts keycloak-config once Keycloak is healthy; wait for it to apply the realm and exit.
"${local_compose[@]}" up --exit-code-from keycloak-config keycloak-config
# The local overlay's demo user, as `docker compose up` creates it after keycloak-config.
"${local_compose[@]}" run --rm --no-deps demo-user

echo
echo "--- First check ---"
ENV_FILE=.env.example KEYCLOAK_URL="$local_url" KEYCLOAK_HOSTNAME="$local_url" EXPECT_DEMO_USER=true \
  python3 tests/smoke_test.py --prepare-reapply

echo
echo "--- Applying the realm again ---"
"${local_compose[@]}" run --rm keycloak-config

echo
echo "--- Check after applying the realm again ---"
ENV_FILE=.env.example KEYCLOAK_URL="$local_url" KEYCLOAK_HOSTNAME="$local_url" EXPECT_DEMO_USER=true \
  python3 tests/smoke_test.py --after-reapply

if [[ "$down_afterwards" == "--down" ]]; then
  "${local_compose[@]}" down --volumes --remove-orphans
fi

echo
echo "=== Production overlay ==="
current=("${production_compose[@]}")
"${production_compose[@]}" down --volumes --remove-orphans
"${production_compose[@]}" up -d --wait keycloak
"${production_compose[@]}" up --exit-code-from keycloak-config keycloak-config

keycloak_container="$("${production_compose[@]}" ps -q keycloak)"
if [[ -n "$(docker port "$keycloak_container")" ]]; then
  echo "FAIL  the production overlay publishes ports on the host: $(docker port "$keycloak_container")"
  exit 1
fi
if [[ "$(docker inspect --format '{{join .Config.Cmd " "}}' "$keycloak_container")" != start ]]; then
  echo "FAIL  Keycloak does not run in start mode in the production overlay"
  exit 1
fi
echo "ok    the production overlay runs Keycloak in start mode and publishes no port"
keycloak_name="$(docker inspect --format '{{.Name}}' "$keycloak_container")"

echo
echo "--- Check from the application stack's network ---"
# MSYS_NO_PATHCONV keeps Git Bash on Windows from rewriting the container paths. `-e VAR` without a
# value passes on a switch only if it is set here, e.g. `REGISTRATION_ALLOWED=false scripts/check.sh`.
MSYS_NO_PATHCONV=1 docker run --rm --network "$apps_network" -v "$repo_dir:/repo:ro" \
  -e ENV_FILE=/repo/.env.example -e KEYCLOAK_URL="$production_url" \
  -e KEYCLOAK_HOSTNAME="$production_url" -e KEYCLOAK_ADMIN_URL="http://${keycloak_name#/}:8081" \
  -e MAILPIT_URL= -e REGISTRATION_ALLOWED -e VERIFY_EMAIL -e RESET_PASSWORD_ALLOWED \
  python:3.12-alpine python3 /repo/tests/smoke_test.py
