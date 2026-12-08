# VitruvAuthService

The Keycloak that the Vitruv web applications share: the
[Methodologist](https://github.com/vitruv-tools/Vitruv-UI-Methodologist) with its
[backend](https://github.com/vitruv-tools/methodologistUI-backend) and
[collaboration server](https://github.com/vitruv-tools/Methodologist-CollaborationService), and
DevWebHub. Users sign in once, on Keycloak's own pages, and both applications identify them by the
same Keycloak user ID (`sub`).

This repository holds the whole setup as code:

| File | What it is |
| --- | --- |
| [`compose.yaml`](compose.yaml) | Keycloak 26.1, its PostgreSQL database, and `keycloak-config`, which applies the realm |
| [`compose.local.yaml`](compose.local.yaml) | Local development: Keycloak on `http://localhost:7668`, Mailpit for its e-mails |
| [`compose.production.yaml`](compose.production.yaml) | A server: Keycloak joins the application stack's network as `keycloak:8081` |
| [`realm/methodologist.json`](realm/methodologist.json) | The realm `methodologist`: settings, roles, clients, e-mail server |
| [`.env.example`](.env.example) | Every setting, with values for local development |
| [`tests/smoke_test.py`](tests/smoke_test.py), [`scripts/check.sh`](scripts/check.sh) | Checks a running Keycloak from the outside, as the applications use it |

## The realm

The realm keeps its name `methodologist`, so the applications' settings and existing tokens' issuer
stay as they are.

| Client | Type | Used by | Sign-in |
| --- | --- | --- | --- |
| `methodologist-frontend` | public | Methodologist frontend | authorization code flow with PKCE (`S256`, required) |
| `devwebhub-frontend` | public | DevWebHub frontend | authorization code flow with PKCE (`S256`, required) |
| `normal-customer-mobile-app` | public | Methodologist backend's `/api/v1/users/login` and the frontend's fast login, until they move to `methodologist-frontend` | password grant, authorization code flow without PKCE |
| `methodologist-backend` | confidential | backend, to call the collaboration server | client credentials, role `methodologist-backend` |
| `collaboration-service` | confidential | collaboration server, to call the backend | client credentials, role `collaboration-service` |

- The two frontend clients accept redirects to any path under their frontend's address
  (`METHODOLOGIST_FRONTEND_URL`, `DEVWEBHUB_FRONTEND_URL`) and a second address of the same
  frontend (`*_ALT_URL`, e.g. the server's IPv6 address). They refuse the password grant and any
  authorization request without a PKCE code challenge. Each environment (local, staging, production)
  runs its own Keycloak with its own frontend addresses in `.env`.
- `normal-customer-mobile-app` is unchanged from today's realm, password grant included. It goes
  away once the backend no longer signs users in itself
  ([methodologistUI-backend#472](https://github.com/vitruv-tools/methodologistUI-backend/issues/472)).
- New users get the realm role `user` (through the default roles), which the backend requires.
  Keycloak gives service accounts the default roles too; the two service-account clients therefore
  have no full scope, and their tokens carry only their own role.
- Sign-up, e-mail verification and password reset happen on Keycloak's pages and are switched on and
  off with `REGISTRATION_ALLOWED`, `VERIFY_EMAIL` and `RESET_PASSWORD_ALLOWED`. Keycloak sends its
  e-mails through the server in `SMTP_*`.

### What applying the realm changes, and what it leaves alone

`keycloak-config` ([keycloak-config-cli](https://github.com/adorsys/keycloak-config-cli)) runs on
every `docker compose up`, applies `realm/methodologist.json` to the running Keycloak, and exits.
It creates the realm if it is missing and otherwise updates what the file contains. It does not touch:

- users, except the two service accounts;
- identity providers, their mappers, authentication flows and the realm's keys, even if they are
  not in the file. The KIT and FeLS sign-ins (`kit`, `fels`, used by the frontend's fast login with
  `kc_idp_hint`) are set up by hand on the server, as their client secrets don't belong in a
  repository;
- anything else it did not create itself. It keeps track of what it created in the realm.

So a change to the realm is a change to this file, and a redeploy applies it. A change made by hand
in the admin console to something the file contains is overwritten on the next deploy.

## Local development

Needs Docker with Compose v2.

```bash
cp .env.example .env
docker compose -f compose.yaml -f compose.local.yaml up -d
```

- Keycloak: <http://localhost:7668>, admin console with `admin` / `admin`. That's the address
  `application-dev.properties` of the backend expects, with the same service-account secrets.
- Mailpit, which catches every e-mail Keycloak sends: <http://localhost:8025>.

To check the setup from scratch (this removes the local stack's data first), run:

```bash
scripts/check.sh
```

It starts the stack, runs `tests/smoke_test.py`, applies the realm a second time and checks again
that this kept a user and an identity provider created by hand. The smoke test checks among other
things that:

- both frontend clients sign a user in with the code flow and PKCE, refuse a request without PKCE,
  a wrong code verifier, an unregistered redirect address and the password grant;
- their tokens carry the claims the backend's sign-in sync needs and the role `user`;
- `normal-customer-mobile-app` still allows the password grant;
- both service accounts get a token with their role and without `user`;
- sign-up and password reset are there exactly when switched on, and the reset e-mail is sent.

## Production

Runs next to the Methodologist stack on the same server and takes over the name `keycloak:8081`
on that stack's Docker network, so its reverse proxy and its backend reach the new Keycloak where
they reached the old one. Nothing is published on the host.

### Before the switch

Find out how the old Keycloak runs, so the new one matches it:

```bash
docker inspect <old keycloak container> \
  --format '{{range .Config.Env}}{{println .}}{{end}}{{.Config.Cmd}}' | grep -E '^KC_|^KEYCLOAK_|\['
```

- `KC_HOSTNAME`, `KC_PROXY_HEADERS` and `KC_HTTP_RELATIVE_PATH`: the frontend's nginx proxies
  `/realms/` to `keycloak:8081`, while the fast login calls `<API base URL>/auth/realms/...`. If the
  old Keycloak serves under `/auth`, set `KEYCLOAK_RELATIVE_PATH=/auth`; if a proxy in front strips
  `/auth`, leave it at `/`. With `KEYCLOAK_HOSTNAME` empty, the token issuer is the address a token
  was requested at; set it if the old Keycloak had a fixed hostname, as the backend's
  `spring.security.oauth2.resourceserver.jwt.issuer-uri` has to match the issuer.
- `KC_DB`: if it is not set (as in the backend's `docker-compose.yaml`, whose `DB_*` variables
  Keycloak 26 ignores), the old Keycloak keeps its data in an H2 file inside the container, under
  `/opt/keycloak/data`. Either way the data moves with an export (below).
- `KEYCLOAK_ADMIN_USERNAME` and `KEYCLOAK_ADMIN_PASSWORD` in `.env` must be the master realm admin
  that the backend signs in with (`keycloak.admin.username` and `keycloak.admin.password`).
- `METHODOLOGIST_BACKEND_CLIENT_SECRET` and `COLLABORATION_SERVICE_CLIENT_SECRET` must be the secrets
  the backend and the collaboration server use in production.
- `SMTP_*`: the e-mail server Keycloak sends from.

### Switching

1. Clone this repository on the server, e.g. to `/opt/vitruv-auth`, and write `.env` from
   `.env.example`: new passwords for the admin and the database, the production frontend addresses
   (e.g. `METHODOLOGIST_FRONTEND_URL=https://mwa.sdq.kastel.kit.edu` and the IPv6 address as
   `METHODOLOGIST_FRONTEND_ALT_URL`), `APPS_NETWORK` (the stack's network, see
   `docker network ls`), and `VERIFY_EMAIL=false` (see below).
2. In the Methodologist stack's folder, stop the old Keycloak and export the realm with its users.
   For an old Keycloak with the H2 file, copy its data out of the stopped container and export in
   a one-off container of the same image:

   ```bash
   OLD=$(docker compose ps -aq keycloak)
   docker compose stop keycloak
   docker cp "$OLD":/opt/keycloak/data ./old-keycloak-data
   docker run --rm --user 0 -v "$PWD/old-keycloak-data:/opt/keycloak/data" \
     "$(docker inspect --format '{{.Config.Image}}' "$OLD")" \
     export --realm methodologist --users realm_file --dir /opt/keycloak/data/export
   cp old-keycloak-data/export/methodologist-realm.json /opt/vitruv-auth/
   ```

   For an old Keycloak with a database, run the same `export` with its `KC_DB*` settings instead.
   The export holds the users with their IDs and password hashes, the realm's signing keys, and the
   KIT and FeLS sign-ins with their secrets: keep it out of every repository, and delete it and
   `old-keycloak-data` after the switch.
3. Remove the old Keycloak from the Methodologist stack (`docker compose rm -f keycloak`, and take
   it out of that stack's compose file), so that only the new one answers to the name `keycloak` on
   the network.
4. In `/opt/vitruv-auth`, import the export into the new database before Keycloak starts, then start
   everything:

   ```bash
   P="docker compose -f compose.yaml -f compose.production.yaml"
   $P up -d --wait keycloak-db
   $P run --rm --no-deps -v "$PWD/methodologist-realm.json:/tmp/methodologist-realm.json:ro" \
     keycloak import --file /tmp/methodologist-realm.json
   $P up -d
   ```

   `up` starts Keycloak and then `keycloak-config`, which adds the new clients and keeps the
   imported users, identity providers and keys (`$P logs keycloak-config` shows how it went).
   Users keep their IDs, which the applications match them by, and their passwords. Tokens the old
   Keycloak issued stay valid, as the signing keys move along.
5. Check it, e.g. with the smoke test run from inside the network (the admin API it uses is not
   behind the frontend's proxy). It creates a user `smoke-test-user` if missing; delete it
   afterwards. Add `KEYCLOAK_RELATIVE_PATH` to the address if you set it:

   ```bash
   docker run --rm --network <APPS_NETWORK> -v "$PWD:/repo:ro" \
     -e KEYCLOAK_URL=http://keycloak:8081 -e MAILPIT_URL= \
     python:3.12-alpine python3 /repo/tests/smoke_test.py
   ```

   Then sign in on the Methodologist with a password and with the KIT sign-in.

### E-mail verification

Leave `VERIFY_EMAIL=false` while the Methodologist backend still signs users in with the password
grant. Users created by the backend's own sign-up have an unverified e-mail address in Keycloak, and
once verification is on, Keycloak refuses their password sign-in. Turn it on when the frontend signs
in through Keycloak's pages
([methodologistUI-backend#465](https://github.com/vitruv-tools/methodologistUI-backend/issues/465)),
after marking the existing users' addresses as verified.

### Updating

```bash
git pull
docker compose -f compose.yaml -f compose.production.yaml up -d
```

To upgrade Keycloak, change `KEYCLOAK_VERSION` together with `KEYCLOAK_CONFIG_CLI_VERSION`: the
`keycloak-config` image is built for one Keycloak version (`<cli version>-<keycloak version>`, see
[its tags](https://hub.docker.com/r/adorsys/keycloak-config-cli/tags)).

## License

[Eclipse Public License 2.0](LICENSE)
