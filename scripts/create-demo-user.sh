#!/usr/bin/env bash
# Creates the demo user of compose.local.yaml in the methodologist realm, unless it exists already,
# so that a developer can sign in to both frontends right after `docker compose up`. Runs in a
# Keycloak container (for kcadm.sh) once keycloak-config has applied the realm. The user gets the
# realm's default roles, `user` included. Local development only: the production overlay has no
# such service.
set -euo pipefail

kcadm=/opt/keycloak/bin/kcadm.sh
config=/tmp/kcadm.config
realm=methodologist

"$kcadm" config credentials --config "$config" --server "${KEYCLOAK_URL%/}" --realm master \
  --user "$KEYCLOAK_ADMIN_USERNAME" --password "$KEYCLOAK_ADMIN_PASSWORD"

existing="$("$kcadm" get users --config "$config" -r "$realm" \
  -q "username=$DEMO_USERNAME" -q exact=true --fields username --format csv --noquotes)"
if [[ -n "$existing" ]]; then
  # Its password may have been changed on purpose; leave the user as it is.
  echo "The demo user $DEMO_USERNAME exists already."
  exit 0
fi

"$kcadm" create users --config "$config" -r "$realm" \
  -s "username=$DEMO_USERNAME" -s "email=$DEMO_USERNAME@vitruv.localhost" \
  -s firstName=Demo -s lastName=User -s enabled=true -s emailVerified=true
"$kcadm" set-password --config "$config" -r "$realm" \
  --username "$DEMO_USERNAME" --new-password "$DEMO_PASSWORD"
echo "Created the demo user $DEMO_USERNAME."
