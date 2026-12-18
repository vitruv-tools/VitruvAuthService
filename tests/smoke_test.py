#!/usr/bin/env python3
"""Checks a running Keycloak of this repository from the outside, as the applications use it.

    python3 tests/smoke_test.py                    check the realm
    python3 tests/smoke_test.py --prepare-reapply  also create an identity provider 'kit' by hand,
                                                   and keep the test user, for the next check
                                                   (never against production)
    python3 tests/smoke_test.py --after-reapply    also check that applying the realm again kept
                                                   the test user and that identity provider

Settings come from .env, or the file named in ENV_FILE (see .env.example), and environment
variables override them:

- KEYCLOAK_URL: the address the checks reach Keycloak at like a browser, with the path it is served
  under there (default http://localhost:7668; on the server KEYCLOAK_HOSTNAME).
- KEYCLOAK_ADMIN_URL: the address of the admin API, if not KEYCLOAK_URL. On the server that is
  http://keycloak:8081 (plus KEYCLOAK_RELATIVE_PATH), as the frontend's proxy does not pass /admin/
  on. The checks also reach Keycloak there the way the backend does, without a proxy.
- KEYCLOAK_HOSTNAME: Keycloak's public URL (default KEYCLOAK_URL). Every URL that Keycloak hands out
  to a browser and the tokens' issuer must start with it, whatever X-Forwarded-Host says.
- MAILPIT_URL: the Mailpit of compose.local.yaml (default http://localhost:8025). Set it empty to
  skip the checks that read the e-mails Keycloak sends.
- EXPECT_DEMO_USER: set to true for the local overlay, whose demo user (DEMO_USERNAME,
  DEMO_PASSWORD) must then sign in to both frontends. Otherwise the checks make sure there is no
  such user, as on a server.

The checks create a user smoke-test-user with a password generated for this run, and delete it at
the end (except with --prepare-reapply, which keeps it for --after-reapply). Only the Python
standard library is used.
"""

import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REALM = "methodologist"
PKCE_CLIENTS = ("methodologist-frontend", "devwebhub-frontend")
DEVWEBHUB_AUDIENCE = "vitruv-devwebhub"
TEST_USER = "smoke-test-user"
# New for every run, so no password of a test user on a real Keycloak is known to anyone else.
TEST_PASSWORD = "Smoke-" + secrets.token_urlsafe(24)
TEST_EMAIL = "smoke-test-user@vitruv.localhost"
HAND_MADE_IDP = "kit"
# The demo user of compose.local.yaml, if .env doesn't name another one.
DEFAULT_DEMO_USERNAME = "demo"
DEFAULT_DEMO_PASSWORD = "vitruv-demo"
# Headers a client can send to make Keycloak build its URLs for another host.
FORGED_HOST = {"X-Forwarded-Host": "attacker.example", "X-Forwarded-Proto": "https"}
HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE_FILE = os.path.join(HERE, "..", ".env.example")


def read_env_file(path):
    settings = {}
    if os.path.exists(path):
        with open(path) as lines:
            for line in lines:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    settings[key] = value
    return settings


def load_settings():
    settings = read_env_file(os.environ.get("ENV_FILE") or os.path.join(HERE, "..", ".env"))
    settings.update(os.environ)
    settings.setdefault("KEYCLOAK_URL", "http://localhost:7668")
    settings.setdefault("MAILPIT_URL", "http://localhost:8025")
    for key in ("KEYCLOAK_ADMIN_URL", "KEYCLOAK_HOSTNAME"):
        if not settings.get(key):
            settings[key] = settings["KEYCLOAK_URL"]
    for key in ("METHODOLOGIST_FRONTEND_ALT_URL", "DEVWEBHUB_FRONTEND_ALT_URL"):
        if not settings.get(key):
            settings[key] = settings[key.replace("_ALT_URL", "_URL")]
    return settings


S = load_settings()
BASE = S["KEYCLOAK_URL"].rstrip("/")
ADMIN_BASE = S["KEYCLOAK_ADMIN_URL"].rstrip("/")
PUBLIC_URL = S["KEYCLOAK_HOSTNAME"].rstrip("/")
ISSUER = PUBLIC_URL + "/realms/" + REALM
REALM_URL = BASE + "/realms/" + REALM
FRONTEND_URLS = {
    "methodologist-frontend": S["METHODOLOGIST_FRONTEND_URL"],
    "devwebhub-frontend": S["DEVWEBHUB_FRONTEND_URL"],
}
# Clients that accept only /login/callback, and /login after signing out. DevWebHub has no fixed
# callback yet, so its client accepts any path of its frontend.
EXACT_CALLBACK_CLIENTS = ("methodologist-frontend",)
failures = []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SecureCookiesOverHttp(http.cookiejar.DefaultCookiePolicy):
    """Keycloak marks its cookies Secure even when it is reached over plain HTTP, on localhost or
    inside a Docker network. Browsers send them to http://localhost as a secure context; Python's
    cookie jar sends them over HTTPS only. This client talks to Keycloak only, so it sends them."""

    def return_ok_secure(self, cookie, request):
        return True


def browser():
    """A client with its own cookies that does not follow redirects, like one browser session."""
    jar = http.cookiejar.CookieJar(policy=SecureCookiesOverHttp())
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())


def call(opener, url, data=None, headers=None, method=None):
    """Returns (status, headers, body) without raising for error statuses. Status 0 means that
    the address could not be reached, e.g. a host Keycloak should not have pointed to."""
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()
    except (urllib.error.URLError, OSError) as error:
        print("      (%s: %s)" % (url, error))
        return 0, {}, ""


def at_keycloak(url):
    """The same path and query at the address the checks reach Keycloak at."""
    parts = urllib.parse.urlsplit(url)
    base = urllib.parse.urlsplit(BASE)
    return urllib.parse.urlunsplit((base.scheme, base.netloc, parts.path, parts.query, ""))


def check(condition, description):
    print(("ok    " if condition else "FAIL  ") + description)
    if not condition:
        failures.append(description)
    return condition


def claims(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def admin_headers():
    status, _, body = call(
        browser(),
        ADMIN_BASE + "/realms/master/protocol/openid-connect/token",
        {
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": S["KEYCLOAK_ADMIN_USERNAME"],
            "password": S["KEYCLOAK_ADMIN_PASSWORD"],
        },
    )
    if status != 200:
        sys.exit("Cannot sign in as the master realm's admin: HTTP %d" % status)
    return {
        "Authorization": "Bearer " + json.loads(body)["access_token"],
        "Content-Type": "application/json",
    }


def admin(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    return call(browser(), ADMIN_BASE + "/admin/realms/" + REALM + path, data, admin_headers(), method)


def set_password(user_id, password):
    return admin(
        "PUT",
        "/users/%s/reset-password" % user_id,
        {"type": "password", "value": password, "temporary": False},
    )


def ensure_test_user():
    """Creates the test user, or gives the one left by an earlier run this run's password."""
    status, _, body = admin("GET", "/users?exact=true&username=" + TEST_USER)
    if status == 200 and json.loads(body):
        user_id = json.loads(body)[0]["id"]
        status, _, _ = set_password(user_id, TEST_PASSWORD)
        if status != 204:
            sys.exit("Cannot set the test user's password: HTTP %d" % status)
        return user_id
    status, headers, _ = admin(
        "POST",
        "/users",
        {
            "username": TEST_USER,
            "email": TEST_EMAIL,
            "emailVerified": True,
            "firstName": "Smoke",
            "lastName": "Test",
            "enabled": True,
            "credentials": [{"type": "password", "value": TEST_PASSWORD, "temporary": False}],
        },
    )
    if status != 201:
        sys.exit("Cannot create the test user: HTTP %d" % status)
    return headers["Location"].rsplit("/", 1)[1]


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


def authorization_url(client_id, redirect_uri, challenge=None, state=None, endpoint="auth"):
    params = {
        "client_id": client_id,
        "response_type": "code",
        "scope": "openid",
        "redirect_uri": redirect_uri,
    }
    if challenge:
        params.update({"code_challenge": challenge, "code_challenge_method": "S256"})
    if state:
        params["state"] = state
    return REALM_URL + "/protocol/openid-connect/" + endpoint + "?" + urllib.parse.urlencode(params)


def query_of(location):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))


def form_action(page, form_id):
    match = re.search(r'<form[^>]*id="%s"[^>]*action="([^"]+)"' % form_id, page) or re.search(
        r'<form[^>]*action="([^"]+)"[^>]*id="%s"' % form_id, page
    )
    return html.unescape(match.group(1)) if match else None


def sign_in(client_id, redirect_uri, verifier, challenge, username=TEST_USER, password=TEST_PASSWORD, label=None):
    """Runs the authorization code flow with PKCE up to the code. Returns (code, state, opener)."""
    label = label or client_id
    opener = browser()
    state = secrets.token_urlsafe(16)
    status, _, page = call(opener, authorization_url(client_id, redirect_uri, challenge, state))
    action = form_action(page, "kc-form-login") if status == 200 else None
    if not check(action is not None, "%s: shows the login page for a request with PKCE" % label):
        return None, None, opener
    status, headers, _ = call(opener, action, {"username": username, "password": password})
    location = headers.get("Location", "") if status == 302 else ""
    returned = query_of(location)
    check(
        location.startswith(redirect_uri) and "code" in returned,
        "%s: redirects back with a code after signing in" % label,
    )
    check(returned.get("state") == state, "%s: returns the state it was sent" % label)
    return returned.get("code"), returned.get("state"), opener


def token(data, base=None):
    url = (base + "/realms/" + REALM if base else REALM_URL) + "/protocol/openid-connect/token"
    status, _, body = call(browser(), url, data)
    return status, json.loads(body) if body.startswith("{") else {}


def check_pkce_client(client_id, user_id):
    redirect_uri = FRONTEND_URLS[client_id] + "/login/callback"
    _, challenge = pkce_pair()

    status, headers, _ = call(browser(), authorization_url(client_id, redirect_uri))
    returned = query_of(headers.get("Location", "")) if status == 302 else {}
    check(
        returned.get("error") == "invalid_request"
        and "code_challenge" in returned.get("error_description", ""),
        "%s: refuses an authorization request without PKCE" % client_id,
    )

    status, _, page = call(
        browser(), authorization_url(client_id, "https://elsewhere.example/cb", challenge)
    )
    check(
        status == 400 and "redirect_uri" in page,
        "%s: refuses a redirect address that is not registered" % client_id,
    )
    if client_id in EXACT_CALLBACK_CLIENTS:
        status, _, page = call(
            browser(), authorization_url(client_id, FRONTEND_URLS[client_id] + "/other", challenge)
        )
        check(
            status == 400 and "redirect_uri" in page,
            "%s: refuses another path of the frontend than /login/callback" % client_id,
        )

    status, body = token(
        {
            "grant_type": "password",
            "client_id": client_id,
            "username": TEST_USER,
            "password": TEST_PASSWORD,
        }
    )
    check(
        status in (400, 401) and body.get("error") == "unauthorized_client",
        "%s: refuses the password grant" % client_id,
    )

    verifier, challenge = pkce_pair()
    code, _, _ = sign_in(client_id, redirect_uri, verifier, challenge)
    if code:
        status, body = token(
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": pkce_pair()[0],
            }
        )
        check(
            status == 400 and body.get("error") == "invalid_grant",
            "%s: refuses to exchange a code with the wrong code verifier" % client_id,
        )

    verifier, challenge = pkce_pair()
    code, _, _ = sign_in(client_id, redirect_uri, verifier, challenge)
    if code:
        status, body = token(
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            }
        )
        if check(status == 200, "%s: exchanges the code with its code verifier" % client_id):
            access = claims(body["access_token"])
            check(access.get("azp") == client_id, "%s: the token names the client" % client_id)
            check(access.get("iss") == ISSUER, "%s: the token's issuer is %s" % (client_id, ISSUER))
            check(access.get("sub") == user_id, "%s: the token's sub is the user's ID" % client_id)
            audience = access.get("aud", [])
            audience = [audience] if isinstance(audience, str) else audience
            if client_id == "devwebhub-frontend":
                check(
                    DEVWEBHUB_AUDIENCE in audience,
                    "%s: the token's audience has %s" % (client_id, DEVWEBHUB_AUDIENCE),
                )
            else:
                check(
                    DEVWEBHUB_AUDIENCE not in audience,
                    "%s: the token's audience does not have %s" % (client_id, DEVWEBHUB_AUDIENCE),
                )
            check(
                "user" in access.get("realm_access", {}).get("roles", []),
                "%s: the user has the 'user' role" % client_id,
            )
            check(
                all(access.get(claim) for claim in ("email", "preferred_username", "given_name", "family_name")),
                "%s: the token has the claims the backend's sign-in sync needs" % client_id,
            )
            check(
                body.get("refresh_token") is not None,
                "%s: issues a refresh token" % client_id,
            )
            if client_id in EXACT_CALLBACK_CLIENTS:
                check_logout(client_id, body.get("id_token"))


def check_logout(client_id, id_token):
    """Signing out (a form POST with the ID token, as the frontend sends it) returns only to /login."""
    url = REALM_URL + "/protocol/openid-connect/logout"
    login_page = FRONTEND_URLS[client_id] + "/login"
    status, headers, _ = call(
        browser(),
        url,
        {"client_id": client_id, "id_token_hint": id_token, "post_logout_redirect_uri": FRONTEND_URLS[client_id] + "/other"},
    )
    check(
        status == 400 and not headers.get("Location"),
        "%s: refuses to return to another path of the frontend after signing out" % client_id,
    )
    status, headers, _ = call(
        browser(),
        url,
        {"client_id": client_id, "id_token_hint": id_token, "post_logout_redirect_uri": login_page},
    )
    location = headers.get("Location", "")
    check(
        status == 302 and location.split("?")[0] == login_page,
        "%s: signs out and returns to /login" % client_id,
    )


def check_demo_user():
    """The demo user of compose.local.yaml signs in to both frontends there, and exists nowhere else."""
    username = S.get("DEMO_USERNAME") or DEFAULT_DEMO_USERNAME
    status, _, body = admin("GET", "/users?exact=true&username=" + urllib.parse.quote(username))
    exists = status == 200 and bool(json.loads(body))
    if S.get("EXPECT_DEMO_USER", "").lower() != "true":
        check(status == 200 and not exists, "there is no demo user '%s' (only the local overlay has one)" % username)
        return
    if not check(exists, "the local overlay created the demo user '%s'" % username):
        return
    password = S.get("DEMO_PASSWORD") or DEFAULT_DEMO_PASSWORD
    for client_id in PKCE_CLIENTS:
        label = "%s, demo user" % client_id
        redirect_uri = FRONTEND_URLS[client_id] + "/login/callback"
        verifier, challenge = pkce_pair()
        code, _, _ = sign_in(client_id, redirect_uri, verifier, challenge, username, password, label)
        if not code:
            continue
        status, body = token(
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            }
        )
        if check(status == 200, "%s: signs in with the code flow and PKCE" % label):
            access = claims(body["access_token"])
            check(
                access.get("preferred_username") == username
                and "user" in access.get("realm_access", {}).get("roles", []),
                "%s: the token is the demo user's and has the role 'user'" % label,
            )


def check_service_account(client_id, secret_key, role):
    status, body = token(
        {"grant_type": "client_credentials", "client_id": client_id, "client_secret": S[secret_key]}
    )
    if check(status == 200, "%s: gets a token with the client credentials grant" % client_id):
        access = claims(body["access_token"])
        roles = access.get("realm_access", {}).get("roles", [])
        check(role in roles, "%s: the token has the realm role '%s'" % (client_id, role))
        check("user" not in roles, "%s: the token does not have the 'user' role" % client_id)
        check(access.get("iss") == ISSUER, "%s: the token's issuer is %s" % (client_id, ISSUER))


def check_old_client():
    """The client of the backend's password grant and of the frontend's fast login."""
    client_id = "normal-customer-mobile-app"
    redirect_uri = FRONTEND_URLS["methodologist-frontend"] + "/login/callback"
    status, _, page = call(browser(), authorization_url(client_id, redirect_uri))
    check(
        status == 200 and form_action(page, "kc-form-login") is not None,
        "%s: the fast login's code flow accepts the frontend's /login/callback" % client_id,
    )
    for other, what in (
        ("https://elsewhere.example/login/callback", "outside the frontend"),
        (FRONTEND_URLS["methodologist-frontend"] + "/other", "to another path of the frontend"),
    ):
        status, _, page = call(browser(), authorization_url(client_id, other))
        check(
            status == 400 and "redirect_uri" in page,
            "%s: refuses a redirect %s, as it has no PKCE" % (client_id, what),
        )
    status, body = token(
        {
            "grant_type": "password",
            "client_id": "normal-customer-mobile-app",
            "username": TEST_USER,
            "password": TEST_PASSWORD,
            "scope": "openid",
        }
    )
    check(
        status == 200 and "access_token" in body,
        "normal-customer-mobile-app: the backend's password grant still works",
    )


def check_self_service():
    enabled = lambda key: S.get(key, "").lower() == "true"
    client_id = "methodologist-frontend"
    redirect_uri = FRONTEND_URLS[client_id] + "/login/callback"
    _, challenge = pkce_pair()

    status, _, page = call(
        browser(), authorization_url(client_id, redirect_uri, challenge, endpoint="registrations")
    )
    has_form = status == 200 and form_action(page, "kc-register-form") is not None
    check(has_form == enabled("REGISTRATION_ALLOWED"), "sign-up page is there only if REGISTRATION_ALLOWED")

    opener = browser()
    status, _, page = call(opener, authorization_url(client_id, redirect_uri, challenge))
    reset = re.search(r'href="([^"]*login-actions/reset-credentials[^"]*)"', page)
    check(bool(reset) == enabled("RESET_PASSWORD_ALLOWED"), "password reset link is there only if RESET_PASSWORD_ALLOWED")
    if not (reset and S.get("MAILPIT_URL")):
        return
    mailpit = S["MAILPIT_URL"].rstrip("/")
    call(browser(), mailpit + "/api/v1/messages", method="DELETE")
    # Asks for the e-mail as an attacker would, to have it sent with a link to their host.
    reset_url = urllib.parse.urljoin(BASE, html.unescape(reset.group(1)))
    status, _, page = call(opener, reset_url, headers=FORGED_HOST)
    action = form_action(page, "kc-reset-password-form")
    if check(action is not None, "password reset: shows the form"):
        check(
            action.startswith(PUBLIC_URL + "/"),
            "password reset: the form posts to KEYCLOAK_HOSTNAME, also for a forged X-Forwarded-Host",
        )
        # Sent to Keycloak even if the form points elsewhere, to see where the e-mail's link goes.
        call(opener, at_keycloak(action), {"username": TEST_USER}, headers=FORGED_HOST)
        message = None
        for _ in range(20):
            _, _, body = call(browser(), mailpit + "/api/v1/messages")
            messages = json.loads(body).get("messages", []) if body.startswith("{") else []
            message = next(
                (m for m in messages if TEST_EMAIL in json.dumps(m.get("To", []))), None
            )
            if message:
                break
            time.sleep(0.5)
        if check(message is not None, "password reset: sends the e-mail through the configured server"):
            _, _, body = call(browser(), mailpit + "/api/v1/message/" + message["ID"])
            content = json.loads(body) if body.startswith("{") else {}
            text = html.unescape(content.get("Text", "") + content.get("HTML", ""))
            links = re.findall(r"https?://[^\s\"'<>]*action-token[^\s\"'<>]*", text)
            check(
                bool(links) and all(link.startswith(PUBLIC_URL + "/") for link in links),
                "password reset: the e-mail's link points to KEYCLOAK_HOSTNAME, also for a forged "
                "X-Forwarded-Host",
            )


def check_hostname():
    """Keycloak builds the URLs it hands out from KEYCLOAK_HOSTNAME, not from request headers."""
    status, _, body = call(
        browser(), REALM_URL + "/.well-known/openid-configuration", headers=FORGED_HOST
    )
    discovery = json.loads(body) if status == 200 and body.startswith("{") else {}
    check(
        discovery.get("issuer") == ISSUER,
        "the issuer is %s, also for a forged X-Forwarded-Host" % ISSUER,
    )
    check(
        discovery.get("authorization_endpoint", "").startswith(PUBLIC_URL + "/"),
        "the login pages are under KEYCLOAK_HOSTNAME, also for a forged X-Forwarded-Host",
    )
    _, challenge = pkce_pair()
    client_id = "methodologist-frontend"
    redirect_uri = FRONTEND_URLS[client_id] + "/login/callback"
    status, _, page = call(
        browser(), authorization_url(client_id, redirect_uri, challenge), headers=FORGED_HOST
    )
    action = form_action(page, "kc-form-login") if status == 200 else None
    check(
        action is not None and action.startswith(PUBLIC_URL + "/"),
        "the login form posts to KEYCLOAK_HOSTNAME, also for a forged X-Forwarded-Host",
    )


def check_backchannel():
    """Services reach Keycloak at another address than browsers do (e.g. the backend at
    http://keycloak:8081). They get the token and key endpoints at that address, and the same
    issuer as everyone else."""
    if ADMIN_BASE == BASE:
        return
    status, _, body = call(browser(), ADMIN_BASE + "/realms/" + REALM + "/.well-known/openid-configuration")
    discovery = json.loads(body) if status == 200 and body.startswith("{") else {}
    check(discovery.get("issuer") == ISSUER, "at %s: the issuer is %s" % (ADMIN_BASE, ISSUER))
    check(
        all(discovery.get(key, "").startswith(ADMIN_BASE + "/") for key in ("token_endpoint", "jwks_uri")),
        "at %s: the token and key endpoints are at that address" % ADMIN_BASE,
    )
    status, body = token(
        {
            "grant_type": "client_credentials",
            "client_id": "methodologist-backend",
            "client_secret": S["METHODOLOGIST_BACKEND_CLIENT_SECRET"],
        },
        ADMIN_BASE,
    )
    check(
        status == 200 and claims(body["access_token"]).get("iss") == ISSUER,
        "at %s: a service account's token has the issuer %s" % (ADMIN_BASE, ISSUER),
    )


def check_password_policy(user_id):
    for password, what in (
        ("Sh0rt!x", "shorter than 8 characters"),
        (TEST_USER, "equal to the username"),
        (TEST_EMAIL, "equal to the e-mail address"),
    ):
        status, _, _ = set_password(user_id, password)
        if not check(status == 400, "the password policy refuses a password %s" % what):
            # The user must not keep a password that is written down in this file.
            set_password(user_id, TEST_PASSWORD)


def check_settings():
    """Catches settings that a server's .env must not have."""
    for key in (
        "KEYCLOAK_HOSTNAME",
        "METHODOLOGIST_FRONTEND_URL",
        "METHODOLOGIST_FRONTEND_ALT_URL",
        "DEVWEBHUB_FRONTEND_URL",
        "DEVWEBHUB_FRONTEND_ALT_URL",
    ):
        check(not S[key].endswith("/"), "%s does not end with a slash" % key)
    if PUBLIC_URL.startswith("https://"):
        example = read_env_file(EXAMPLE_FILE)
        for key in (
            "KEYCLOAK_ADMIN_PASSWORD",
            "KEYCLOAK_DB_PASSWORD",
            "METHODOLOGIST_BACKEND_CLIENT_SECRET",
            "COLLABORATION_SERVICE_CLIENT_SECRET",
        ):
            check(
                bool(S.get(key)) and S.get(key) != example.get(key),
                "%s is not the development value from .env.example" % key,
            )


def ensure_hand_made_idp():
    """An identity provider that is not in the realm file, like the KIT sign-in on production."""
    status, _, _ = admin("GET", "/identity-provider/instances/" + HAND_MADE_IDP)
    if status == 200:
        return
    status, _, _ = admin(
        "POST",
        "/identity-provider/instances",
        {
            "alias": HAND_MADE_IDP,
            "providerId": "oidc",
            "enabled": True,
            "config": {
                "authorizationUrl": "https://idp.example/auth",
                "tokenUrl": "https://idp.example/token",
                "clientId": "methodologist",
                "clientSecret": "not-a-secret",
                "clientAuthMethod": "client_secret_post",
            },
        },
    )
    check(status == 201, "created the hand-made identity provider '%s'" % HAND_MADE_IDP)


def main():
    after_reapply = "--after-reapply" in sys.argv[1:]
    prepare_reapply = "--prepare-reapply" in sys.argv[1:]
    check_settings()
    status, _, body = call(browser(), REALM_URL + "/.well-known/openid-configuration")
    if not check(status == 200, "the realm '%s' is served at %s" % (REALM, REALM_URL)):
        sys.exit(1)
    discovery = json.loads(body)
    check(
        "S256" in discovery.get("code_challenge_methods_supported", []),
        "the realm supports PKCE with S256",
    )
    check_hostname()
    check_backchannel()

    if after_reapply:
        status, _, _ = admin("GET", "/identity-provider/instances/" + HAND_MADE_IDP)
        check(status == 200, "applying the realm again kept the identity provider '%s'" % HAND_MADE_IDP)
        status, _, body = admin("GET", "/users?exact=true&username=" + TEST_USER)
        check(status == 200 and len(json.loads(body)) == 1, "applying the realm again kept the user")

    user_id = ensure_test_user()
    try:
        for client_id in PKCE_CLIENTS:
            check_pkce_client(client_id, user_id)
        check_old_client()
        check_service_account("methodologist-backend", "METHODOLOGIST_BACKEND_CLIENT_SECRET", "methodologist-backend")
        check_service_account("collaboration-service", "COLLABORATION_SERVICE_CLIENT_SECRET", "collaboration-service")
        check_self_service()
        check_password_policy(user_id)
        check_demo_user()
        if prepare_reapply:
            ensure_hand_made_idp()
    finally:
        # --prepare-reapply keeps the user for --after-reapply, which sets a new password for it.
        if not prepare_reapply:
            status, _, _ = admin("DELETE", "/users/" + user_id)
            check(status == 204, "deleted the test user")

    print()
    if failures:
        print("%d check(s) failed" % len(failures))
        sys.exit(1)
    print("All checks passed")


if __name__ == "__main__":
    main()
