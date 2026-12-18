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
| [`compose.yaml`](compose.yaml) | Keycloak 26.8, its PostgreSQL database, and `keycloak-config`, which applies the realm |
| [`compose.local.yaml`](compose.local.yaml) | Local development: Keycloak on `http://localhost:7668`, Mailpit for its e-mails |
| [`compose.production.yaml`](compose.production.yaml) | A server: Keycloak joins the application stack's network as `keycloak:8081` |
| [`realm/methodologist.json`](realm/methodologist.json) | The realm `methodologist`: settings, roles, clients, e-mail server |
| [`.env.example`](.env.example) | Every setting, with values for local development |
| [`tests/smoke_test.py`](tests/smoke_test.py), [`scripts/check.sh`](scripts/check.sh) | Checks a running Keycloak from the outside, as the applications use it; CI runs them on every pull request |

## The realm

The realm keeps its name `methodologist`, so the applications' settings and existing tokens' issuer
stay as they are.

| Client | Type | Used by | Sign-in |
| --- | --- | --- | --- |
| `methodologist-frontend` | public | Methodologist frontend | authorization code flow with PKCE (`S256`, required), back to `/login/callback` |
| `devwebhub-frontend` | public | DevWebHub frontend | authorization code flow with PKCE (`S256`, required) |
| `normal-customer-mobile-app` | public | Methodologist backend's `/api/v1/users/login` and the fast login of frontends before [Vitruv-UI-Methodologist#789](https://github.com/vitruv-tools/Vitruv-UI-Methodologist/pull/789) | password grant, authorization code flow without PKCE back to the Methodologist frontend |
| `methodologist-backend` | confidential | backend, to call the collaboration server | client credentials, role `methodologist-backend` |
| `collaboration-service` | confidential | collaboration server, to call the backend | client credentials, role `collaboration-service` |

- Each frontend client works for its frontend's address (`METHODOLOGIST_FRONTEND_URL`,
  `DEVWEBHUB_FRONTEND_URL`) and a second address of the same frontend (`*_ALT_URL`, e.g. the
  server's IPv6 address). `methodologist-frontend` accepts only `/login/callback` there as redirect
  address, and `/login` after signing out: the paths the Methodologist frontend uses since
  Vitruv-UI-Methodologist#789, for signing in and up, the password change and the e-mail links.
  `devwebhub-frontend` accepts any path until DevWebHub has a fixed callback. Both refuse the
  password grant and any authorization request without a PKCE code challenge. Each environment
  (local, staging, production) runs its own Keycloak with its own frontend addresses in `.env`.
- Tokens of `devwebhub-frontend` carry the audience `vitruv-devwebhub`, which the DevWebHub backend
  requires ([Vitruv-DevWebHub-Backend#41](https://github.com/vitruv-tools/Vitruv-DevWebHub-Backend/issues/41));
  tokens of `methodologist-frontend` don't.
- `normal-customer-mobile-app` is today's client, password grant included. Its redirects used to be
  relative (`/*`), i.e. relative to whatever host a request named. As it runs the code flow without
  PKCE, it now accepts only the fast login's callback, `/login/callback` at the Methodologist
  frontend's two addresses. The frontend from Vitruv-UI-Methodologist#789 no longer uses it. It goes
  away once the backend no longer signs users in itself
  ([methodologistUI-backend#472](https://github.com/vitruv-tools/methodologistUI-backend/issues/472)).
- New users get the realm role `user` (through the default roles), which the backend requires.
  Keycloak gives service accounts the default roles too; the two service-account clients therefore
  have no full scope, and their tokens carry only their own role.
- Sign-up, e-mail verification and password reset happen on Keycloak's pages and are switched on and
  off with `REGISTRATION_ALLOWED`, `VERIFY_EMAIL` and `RESET_PASSWORD_ALLOWED`. Keycloak sends its
  e-mails through the server in `SMTP_*`.
- Passwords need 8 to 256 characters and may not be the username or e-mail address, or one of the
  last three passwords. That's what the Methodologist's own sign-up form allows today, so it keeps
  working until sign-up moves to Keycloak's pages.
- Keycloak builds every URL it sends a browser to (login pages, the links in its e-mails) and the
  tokens' issuer from `KEYCLOAK_HOSTNAME`, never from a request's `Host` or `X-Forwarded-Host`,
  which a client can forge. All tokens therefore have the issuer
  `<KEYCLOAK_HOSTNAME>/realms/methodologist`, whether a frontend or a service asked for them. Only
  the endpoints services call directly (token, keys, user info, introspection) are given under the
  address a request came in at, so services can keep using another address, e.g.
  `http://keycloak:8081`.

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
- A demo user, `demo` / `vitruv-demo` (`DEMO_USERNAME`, `DEMO_PASSWORD` in `.env`), with the role
  `user`, to sign in to both frontends right away. The service `demo-user` of `compose.local.yaml`
  creates it once the realm is applied and leaves an existing one alone. Only the local overlay has
  it: staging and production get no user with a known password.

To check the setup from scratch, run:

```bash
scripts/check.sh
```

It works in throwaway stacks of its own (Compose projects `vitruv-auth-check` and
`vitruv-auth-check-production`) with the values of `.env.example`. It uses none of `.env`'s values
and never touches the stack started above, whose data it can't remove. It refuses to start while
that stack runs, as both use the ports 7668 and 8025 (stop it with
`docker compose -f compose.yaml -f compose.local.yaml stop`; its data stays). It

1. starts the stack with the local overlay, creates the demo user, runs `tests/smoke_test.py`,
   applies the realm a second time and checks again that this kept a user and an identity provider
   created by hand;
2. starts it with the production overlay on a network standing in for the application stack's,
   checks that Keycloak runs in `start` mode and publishes no port, and runs the smoke test from a
   container on that network, also reaching Keycloak there under a second address as a service
   would.

Without `--down` it leaves both check stacks running for a look at them, the local one on the ports
7668 and 8025, so the stack above can't start next to it; `scripts/check.sh --down` removes them and
their data at the end, as CI does on every pull request. The smoke test checks among other things
that:

- both frontend clients sign a user in with the code flow and PKCE, refuse a request without PKCE,
  a wrong code verifier, an unregistered redirect address and the password grant;
- `methodologist-frontend` refuses other paths of its frontend than `/login/callback`, and signing
  out (with the ID token, as the frontend POSTs it) returns to `/login` only;
- their tokens carry the claims the backend's sign-in sync needs, the role `user`, the issuer
  `<KEYCLOAK_HOSTNAME>/realms/methodologist`, and the DevWebHub audience only for DevWebHub;
- `normal-customer-mobile-app` still allows the password grant and the fast login's redirect, and
  refuses other redirect addresses;
- both service accounts get a token with their role and without `user`, and a service reaching
  Keycloak under another address gets the token and key endpoints there and the same issuer;
- sign-up and password reset are there exactly when switched on, the reset e-mail is sent, and
  neither its link nor the login pages follow a forged `X-Forwarded-Host`;
- the password policy refuses short passwords and the username or e-mail address as password;
- the local overlay's demo user signs in to both frontends with the code flow and PKCE and has the
  role `user`, and anywhere else (the production overlay, a server) there is no demo user.

It creates the user `smoke-test-user` with a password generated for the run and deletes it again.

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
  `/realms/` to `keycloak:8081`, while the frontend signs in at `<API base URL>/auth/realms/...`. If the
  old Keycloak serves under `/auth`, set `KEYCLOAK_RELATIVE_PATH=/auth`; if a proxy in front strips
  `/auth`, leave it at `/`.
- The issuer. `KEYCLOAK_HOSTNAME` is Keycloak's public URL, with `https://` and the path browsers
  use, e.g. `https://mwa.sdq.kastel.kit.edu/auth`; every token's issuer becomes
  `<KEYCLOAK_HOSTNAME>/realms/methodologist`. If the old Keycloak had `KC_HOSTNAME` set, use that
  URL, and the issuer stays as it is. If it took its address from each request, its tokens' issuer
  was the address they were requested at. Before step 4, make both applications accept the new
  issuer, and keep the old ones until the old tokens have expired:
  - the backend: add it to `app.security.additional-issuers`. Changing
    `spring.security.oauth2.resourceserver.jwt.issuer-uri` instead would also move where the backend
    fetches the keys from (`<issuer-uri>/protocol/openid-connect/certs`), unless
    `spring.security.oauth2.resourceserver.jwt.jwk-set-uri` is set;
  - the collaboration server: set `KEYCLOAK_ISSUER` to the full issuer, as it reaches Keycloak at
    `http://keycloak:8081`, not at the public URL.

  Services that reach Keycloak at `http://keycloak:8081` keep doing so: their token and key
  endpoints stay at that address.
- What browsers reach at `KEYCLOAK_HOSTNAME`. Keycloak now sends every browser there, whichever
  address it opened, so the proxy in front must pass `<KEYCLOAK_HOSTNAME>/realms/` and
  `<KEYCLOAK_HOSTNAME>/resources/` (the login pages' CSS and JavaScript) on to `keycloak:8081`.
  It must be the Methodologist frontend build's `REACT_APP_KEYCLOAK_URL`, path included
  (`https://mwa.sdq.kastel.kit.edu/auth` in its `.env.production`): the frontend sends browsers
  there, and Keycloak's cookies belong to the host and path a browser opened. Frontends before
  Vitruv-UI-Methodologist#789 open `<REACT_APP_KEYCLOAK_BASE_URL or REACT_APP_API_BASE_URL>/auth`
  for the fast login, the same address.
  The KIT and FeLS registrations must accept
  `<KEYCLOAK_HOSTNAME>/realms/methodologist/broker/<kit|fels>/endpoint` as redirect address.
- The admin console isn't public: the frontend's proxy doesn't pass `/admin/` on. To use it, find
  the container's address (`docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' vitruv-auth-keycloak-1`),
  open a tunnel (`ssh -L 8081:<that address>:8081 <server>`), set
  `KEYCLOAK_HOSTNAME_ADMIN=http://localhost:8081` in `.env`, run `$P up -d` (step 4), and open
  <http://localhost:8081/admin/>. Signing in to the console still happens at
  `<KEYCLOAK_HOSTNAME>/realms/master/`, i.e. through the frontend's proxy.
- The old realm's password policy (Realm settings > Authentication > Policies, or `passwordPolicy`
  in the export) and Frontend URL (Realm settings > General, or `frontendUrl` in the export). The
  realm file sets its own policy and replaces the old one, so carry stricter terms over into
  `realm/methodologist.json`. A Frontend URL wins over `KEYCLOAK_HOSTNAME` for this realm: use the
  same URL for `KEYCLOAK_HOSTNAME`, or clear it after step 4.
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
   `.env.example`. These values must not stay as they are there:
   - `KEYCLOAK_ADMIN_PASSWORD` (and `KEYCLOAK_ADMIN_USERNAME`): the master realm admin the backend
     signs in with, see above;
   - `KEYCLOAK_DB_PASSWORD`: a new password;
   - `METHODOLOGIST_BACKEND_CLIENT_SECRET` and `COLLABORATION_SERVICE_CLIENT_SECRET`: the secrets of
     production, see above;
   - `KEYCLOAK_HOSTNAME`: the public URL, see above;
   - the frontend addresses, without a slash at the end, e.g.
     `METHODOLOGIST_FRONTEND_URL=https://mwa.sdq.kastel.kit.edu` and the IPv6 address as
     `METHODOLOGIST_FRONTEND_ALT_URL`;
   - `APPS_NETWORK`: the stack's network, see `docker network ls`;
   - `KEYCLOAK_PROXY_TRUSTED_ADDRESSES`: the subnet(s) of that network, the only addresses Keycloak
     takes `X-Forwarded-*` headers from (its reverse proxy is in it), as printed by
     `docker network inspect <APPS_NETWORK> --format '{{range $i, $c := .IPAM.Config}}{{if $i}},{{end}}{{$c.Subnet}}{{end}}'`;
   - `KEYCLOAK_RELATIVE_PATH`, if the old Keycloak served under `/auth`, see above;
   - `SMTP_*`;
   - `VERIFY_EMAIL=false` and `REGISTRATION_ALLOWED=false` (see below), and `RESET_PASSWORD_ALLOWED`
     as wanted; it needs a working `SMTP_*`. The old realm had sign-up and password reset off.

   The smoke test of step 5 fails if a password or secret is still the one from `.env.example`.
2. In the Methodologist stack's folder, stop the old Keycloak and export the realm with its users
   to a folder outside this repository's clone, e.g. `/root/keycloak-export`. For an old Keycloak
   with the H2 file, copy its data out of the stopped container and export in a one-off container
   of the same image:

   ```bash
   OLD=$(docker compose ps -aq keycloak)
   EXPORT=/root/keycloak-export
   mkdir -p "$EXPORT" && chmod 700 "$EXPORT"
   docker compose stop keycloak
   docker cp "$OLD":/opt/keycloak/data "$EXPORT/old-keycloak-data"
   docker run --rm --user 0 -v "$EXPORT/old-keycloak-data:/opt/keycloak/data" \
     "$(docker inspect --format '{{.Config.Image}}' "$OLD")" \
     export --realm methodologist --users realm_file --dir /opt/keycloak/data/export
   cp "$EXPORT/old-keycloak-data/export/methodologist-realm.json" "$EXPORT/"
   ```

   For an old Keycloak with a database, run the same `export` with its `KC_DB*` settings instead.
   The export holds the users with their IDs and password hashes, the realm's signing keys, and the
   KIT and FeLS sign-ins with their secrets: keep it out of every repository (`.gitignore` ignores
   realm exports in case one lands in the clone anyway), and delete `$EXPORT` once the new Keycloak
   runs and has been checked.
3. Take the old Keycloak out of the Methodologist stack's compose file, including the
   `depends_on: keycloak` entries of its other services, so that only the new one answers to the
   name `keycloak` on the network. Leave its stopped container until step 5 has passed. To go back,
   run `$P down` in `/opt/vitruv-auth`, put the service back, run `docker compose up -d keycloak` in
   the Methodologist stack's folder and restart its frontend container (see step 4). Once the new
   Keycloak has been checked, remove the old container (`docker rm "$OLD"`) and `$EXPORT`.
4. In `/opt/vitruv-auth`, import the export into the new database before Keycloak starts, then start
   everything:

   ```bash
   P="docker compose -f compose.yaml -f compose.production.yaml"
   EXPORT=/root/keycloak-export
   $P up -d --wait keycloak-db
   $P run --rm --no-deps -v "$EXPORT/methodologist-realm.json:/tmp/methodologist-realm.json:ro" \
     keycloak import --file /tmp/methodologist-realm.json
   $P up -d
   ```

   `up` starts Keycloak and then `keycloak-config`, which adds the new clients and keeps the
   imported users, identity providers and keys (`$P logs keycloak-config` shows how it went).
   Users keep their IDs, which the applications match them by, and their passwords. Their sessions
   don't move (an export holds none): access tokens of the old Keycloak are accepted until they
   expire, as the signing keys move along and as long as the applications still accept their
   issuer, but refresh tokens no longer work, so everyone signs in again once. Only the realm
   `methodologist` moves; the import creates a new master realm with the admin from `.env` as its
   only user.

   Then restart the Methodologist frontend's container in that stack's folder
   (`docker compose restart <frontend service>`): its nginx looks up `keycloak` only when it starts
   and would keep proxying `/realms/` to the old container's address.
5. In `/opt/vitruv-auth`, check it with the smoke test, from a container on the application stack's
   network (it reads `.env` and `.env.example` from the clone). It goes through the public URL like
   a browser, so the server must reach its own public address, and to the admin API, which is not
   behind the frontend's proxy, at `keycloak:8081`; that is also how the backend reaches Keycloak.
   It creates the user `smoke-test-user` with a password generated for the run and deletes it at
   the end. Replace `<APPS_NETWORK>` and `<KEYCLOAK_HOSTNAME>` with the values from `.env`, and add
   `KEYCLOAK_RELATIVE_PATH` to the admin address if you set it:

   ```bash
   docker run --rm --network <APPS_NETWORK> -v "$PWD:/repo:ro" \
     -e KEYCLOAK_URL=<KEYCLOAK_HOSTNAME> -e KEYCLOAK_ADMIN_URL=http://keycloak:8081 -e MAILPIT_URL= \
     python:3.12-alpine python3 /repo/tests/smoke_test.py
   ```

   Then sign in on the Methodologist with a password and with the KIT sign-in. Don't run
   `scripts/check.sh` on the server: it is for development and CI, and refuses to run there.

### E-mail verification

Leave `VERIFY_EMAIL=false` while the Methodologist backend still signs users in with the password
grant. Users created by the backend's own sign-up have an unverified e-mail address in Keycloak, and
once verification is on, Keycloak refuses their password sign-in. Turn it on together with
`REGISTRATION_ALLOWED` and `RESET_PASSWORD_ALLOWED` when the frontend from
[Vitruv-UI-Methodologist#789](https://github.com/vitruv-tools/Vitruv-UI-Methodologist/pull/789)
is deployed, after marking the existing users' addresses as verified: that frontend signs everyone
in, up and through password resets on Keycloak's pages only, so its *Sign Up* needs registration on.

Keep `REGISTRATION_ALLOWED=false` as long as `VERIFY_EMAIL=false`: Keycloak's sign-up would accept
any e-mail address unchecked, and the backend's sign-in sync takes it as verified (it creates the
user as verified and gives it the pending project invitations for that address). Switch both on
together.

### Updating

Back up the database first: Keycloak migrates it on start and can't go back, and a new major
version of PostgreSQL needs a dump and restore.

```bash
P="docker compose -f compose.yaml -f compose.production.yaml"
$P exec -T keycloak-db pg_dump -U keycloak keycloak > "/root/keycloak-$(date +%F).sql"
git pull
$P up -d
```

The versions are fixed in `compose.yaml`, so an upgrade is a reviewed change to this repository,
not a setting of one server. To upgrade Keycloak, change its image together with that of
`keycloak-config`, which is built for one Keycloak version (`<cli version>-<Keycloak version>`, see
[its tags](https://hub.docker.com/r/adorsys/keycloak-config-cli/tags)). If a Keycloak patch release
has no image yet, use the one for the latest earlier patch release of the same minor version, let
`scripts/check.sh` confirm that they work together, and switch to the exact one once it exists.
Check Keycloak's [security advisories](https://github.com/keycloak/keycloak/security/advisories)
when choosing the version.

## License

[Eclipse Public License 2.0](LICENSE)
