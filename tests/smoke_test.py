#!/usr/bin/env python3
"""Checks a running Keycloak of this repository from the outside, as the applications use it.

    python3 tests/smoke_test.py                    check the realm
    python3 tests/smoke_test.py --prepare-reapply  also create an identity provider 'kit' by hand,
                                                   for the next check (never against production)
    python3 tests/smoke_test.py --after-reapply    also check that applying the realm again kept
                                                   the test user and that identity provider

Settings come from .env (see .env.example), and environment variables override them. KEYCLOAK_URL
is the address Keycloak is reached at, including KEYCLOAK_RELATIVE_PATH if that is set (default
http://localhost:7668), MAILPIT_URL that of the Mailpit of compose.local.yaml (default
http://localhost:8025; set it empty to skip sending the password reset e-mail). The checks create a
user smoke-test-user in the realm if it is missing. Only the Python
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
TEST_USER = "smoke-test-user"
TEST_PASSWORD = "Smoke-test-password-1"
TEST_EMAIL = "smoke-test-user@vitruv.localhost"
HAND_MADE_IDP = "kit"


def load_settings():
    settings = {}
    env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
    if os.path.exists(env_file):
        with open(env_file) as lines:
            for line in lines:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    settings[key] = value
    settings.update(os.environ)
    settings.setdefault("KEYCLOAK_URL", "http://localhost:7668")
    settings.setdefault("MAILPIT_URL", "http://localhost:8025")
    for key in ("METHODOLOGIST_FRONTEND_ALT_URL", "DEVWEBHUB_FRONTEND_ALT_URL"):
        if not settings.get(key):
            settings[key] = settings[key.replace("_ALT_URL", "_URL")]
    return settings


S = load_settings()
BASE = S["KEYCLOAK_URL"].rstrip("/")
REALM_URL = BASE + "/realms/" + REALM
FRONTEND_URLS = {
    "methodologist-frontend": S["METHODOLOGIST_FRONTEND_URL"],
    "devwebhub-frontend": S["DEVWEBHUB_FRONTEND_URL"],
}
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
    """Returns (status, headers, body) without raising for error statuses."""
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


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
        BASE + "/realms/master/protocol/openid-connect/token",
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
    return call(browser(), BASE + "/admin/realms/" + REALM + path, data, admin_headers(), method)


def ensure_test_user():
    status, _, body = admin("GET", "/users?exact=true&username=" + TEST_USER)
    if status == 200 and json.loads(body):
        return json.loads(body)[0]["id"]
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


def sign_in(client_id, redirect_uri, verifier, challenge):
    """Runs the authorization code flow with PKCE up to the code. Returns (code, state, opener)."""
    opener = browser()
    state = secrets.token_urlsafe(16)
    status, _, page = call(opener, authorization_url(client_id, redirect_uri, challenge, state))
    action = form_action(page, "kc-form-login") if status == 200 else None
    if not check(action is not None, "%s: shows the login page for a request with PKCE" % client_id):
        return None, None, opener
    status, headers, _ = call(opener, action, {"username": TEST_USER, "password": TEST_PASSWORD})
    location = headers.get("Location", "") if status == 302 else ""
    returned = query_of(location)
    check(
        location.startswith(redirect_uri) and "code" in returned,
        "%s: redirects back with a code after signing in" % client_id,
    )
    check(returned.get("state") == state, "%s: returns the state it was sent" % client_id)
    return returned.get("code"), returned.get("state"), opener


def token(data):
    status, _, body = call(browser(), REALM_URL + "/protocol/openid-connect/token", data)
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
            check(access.get("sub") == user_id, "%s: the token's sub is the user's ID" % client_id)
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


def check_service_account(client_id, secret_key, role):
    status, body = token(
        {"grant_type": "client_credentials", "client_id": client_id, "client_secret": S[secret_key]}
    )
    if check(status == 200, "%s: gets a token with the client credentials grant" % client_id):
        roles = claims(body["access_token"]).get("realm_access", {}).get("roles", [])
        check(role in roles, "%s: the token has the realm role '%s'" % (client_id, role))
        check("user" not in roles, "%s: the token does not have the 'user' role" % client_id)


def check_old_client():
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
    status, _, page = call(opener, urllib.parse.urljoin(BASE, html.unescape(reset.group(1))))
    action = form_action(page, "kc-reset-password-form")
    if check(action is not None, "password reset: shows the form"):
        call(opener, action, {"username": TEST_USER})
        received = False
        for _ in range(20):
            _, _, body = call(browser(), mailpit + "/api/v1/messages")
            messages = json.loads(body).get("messages", []) if body.startswith("{") else []
            if any(TEST_EMAIL in json.dumps(message.get("To", [])) for message in messages):
                received = True
                break
            time.sleep(0.5)
        check(received, "password reset: sends the e-mail through the configured server")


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
    status, _, body = call(browser(), REALM_URL + "/.well-known/openid-configuration")
    if not check(status == 200, "the realm '%s' is served at %s" % (REALM, REALM_URL)):
        sys.exit(1)
    discovery = json.loads(body)
    check(
        "S256" in discovery.get("code_challenge_methods_supported", []),
        "the realm supports PKCE with S256",
    )

    if after_reapply:
        status, _, _ = admin("GET", "/identity-provider/instances/" + HAND_MADE_IDP)
        check(status == 200, "applying the realm again kept the identity provider '%s'" % HAND_MADE_IDP)
        status, _, body = admin("GET", "/users?exact=true&username=" + TEST_USER)
        check(status == 200 and len(json.loads(body)) == 1, "applying the realm again kept the user")

    user_id = ensure_test_user()
    for client_id in PKCE_CLIENTS:
        check_pkce_client(client_id, user_id)
    check_old_client()
    check_service_account("methodologist-backend", "METHODOLOGIST_BACKEND_CLIENT_SECRET", "methodologist-backend")
    check_service_account("collaboration-service", "COLLABORATION_SERVICE_CLIENT_SECRET", "collaboration-service")
    check_self_service()
    if "--prepare-reapply" in sys.argv[1:]:
        ensure_hand_made_idp()

    print()
    if failures:
        print("%d check(s) failed" % len(failures))
        sys.exit(1)
    print("All checks passed")


if __name__ == "__main__":
    main()
