"""E30-S14: a test AI assistant. No network: one client document held in a fake adapter, a PKCE
pair and the token calls, run through the app's own test client."""

import base64
import hashlib
from contextlib import contextmanager
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import Depends, Request

from flo.api import oauth
from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.authz import public_route
from flo.kernel.ports.client_metadata import ClientDocument, ClientMetadataError
from flo.kernel.tenancy.context import current_scope
from tests.isolation.test_real_sessions import client, headers
from tests.org.test_bootstrap import connection_url

CLIENT_ID = "https://assistant.example/client.json"
REDIRECT = "http://127.0.0.1:33418/callback"
VERIFIER = "v" * 43
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
)
RESOURCE = "https://xlr8flo.summello.com/api/v1/mcp"
STATE = "st-0001"


class FakeClients:
    def __init__(self):
        self.documents = {CLIENT_ID: ClientDocument("Desk Assistant", (REDIRECT,))}
        self.fetched = []

    def fetch(self, client_id):
        self.fetched.append(client_id)
        if client_id not in self.documents:
            raise ClientMetadataError("unknown")
        return self.documents[client_id]


@public_route
async def probe(request: Request, access=Depends(oauth.assistant_connection)):
    """Stands where E30-S15's endpoint will, to use the bearer dependency."""
    session = getattr(request.state, "session", None)
    return {
        "org_id": str(current_scope().org_id),
        "identity_id": str(access.identity_id),
        "cookie_session": session is not None,
    }


@contextmanager
def assistant_world(conn, monkeypatch, *, enabled=True):
    for name, value in {
        "DATABASE_URL": connection_url(conn),
        "MFA_ENCRYPTION_KEY": "A" * 43,
        "FLO_IDENTITY_ARGON2_TIME_COST": "1",
        "FLO_IDENTITY_ARGON2_MEMORY_COST_KIB": "8192",
        "FLO_LOGIN_THROTTLE_JITTER_MIN_MS": "0",
        "FLO_LOGIN_THROTTLE_JITTER_MAX_MS": "0",
        "FLO_AI_ASSISTANTS_ENABLED": "true" if enabled else "false",
    }.items():
        monkeypatch.setenv(name, value)
    clients = FakeClients()
    before = list(app.router.routes)
    app.add_api_route("/api/v1/mcp", probe, methods=["GET", "POST"])
    app.router.routes.insert(0, app.router.routes.pop())  # ahead of E30-S15's real endpoint
    app.dependency_overrides[require_origin_secret] = lambda: None
    app.dependency_overrides[oauth.get_client_metadata] = lambda: clients
    app.middleware_stack = None
    try:
        yield clients
    finally:
        app.router.routes[:] = before
        app.dependency_overrides.clear()
        app.middleware_stack = None


def query(**changed):
    values = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "scope": "read",
        "state": STATE,
    } | changed
    return "?" + urlencode({k: v for k, v in values.items() if v is not None})


def answer(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def shown(browser):
    """The organization the consent page would name now."""
    current = await browser.get("/api/v1/auth/organizations")
    return current.json()["current_org_id"]


async def consent(browser, text=None, organization=None):
    body = {
        "query": text or query(),
        "expected_organization_id": organization or await shown(browser),
    }
    return await browser.post("/api/v1/oauth/consent", json=body, headers=headers(browser))


async def code_for(browser, text=None):
    response = await consent(browser, text)
    assert response.status_code == 200, response.text
    return answer(response.json()["redirect_to"])["code"]


async def token(**form):
    async with client(app) as anonymous:
        return await anonymous.post("/api/v1/oauth/token", data=form)


def code_form(code, **changed):
    return {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
        "resource": RESOURCE,
    } | changed


def refresh_form(refresh_token, **changed):
    return {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": CLIENT_ID,
        "resource": RESOURCE,
    } | changed


async def connect(browser):
    response = await token(**code_form(await code_for(browser)))
    assert response.status_code == 200, response.text
    return response.json()


async def revoke(value, client_id=CLIENT_ID):
    async with client(app) as anonymous:
        return await anonymous.post(
            "/api/v1/oauth/revoke", data={"token": value, "client_id": client_id}
        )


async def use(access_token):
    async with client(app) as anonymous:
        return await anonymous.get(
            "/api/v1/mcp", headers={"Authorization": f"Bearer {access_token}"}
        )
