"""The real application with signup switched on, for the E18-S02 suites."""

from __future__ import annotations

import asyncio
import json as jsonlib
from urllib.parse import parse_qs, urlsplit

import httpx
import psycopg
import pytest

from flo.api import signup as signup_api
from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.config import Settings
from flo.kernel.logging import correlation_context
from flo.kernel.session import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from flo.modules.org.signup import SignupService
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url

PASSWORD = "a long disposable signup passphrase"
IP = "203.0.113.5"


@pytest.fixture
def signup_db(bootstrap_db, monkeypatch):
    for name, value in {
        "DATABASE_URL": connection_url(bootstrap_db),
        "MFA_ENCRYPTION_KEY": "A" * 43,
        "FLO_IDENTITY_ARGON2_TIME_COST": "1",
        "FLO_IDENTITY_ARGON2_MEMORY_COST_KIB": "8192",
        "FLO_IDENTITY_ARGON2_PARALLELISM": "1",
        "FLO_SIGNUP_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(signup_api, "_SIGNUP_MIN_SECONDS", 0.0)
    app.dependency_overrides[require_origin_secret] = lambda: None
    app.middleware_stack = None
    yield bootstrap_db
    app.dependency_overrides.clear()
    app.middleware_stack = None


def form(email="new@acme.example", **changes):
    body = {
        "full_name": "Ada Admin",
        "company": "Acme Works",
        "email": email,
    }
    return {**body, **changes}


def client(ip=IP):
    transport = httpx.ASGITransport(app=app, client=(ip, 40000), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="https://testserver")


async def csrf_headers(browser):
    await browser.get("/api/v1/auth/csrf")
    return {CSRF_HEADER_NAME: browser.cookies[CSRF_COOKIE_NAME]}


def post(path, json=None, *, ip=IP, headers=None):
    async def send():
        async with client(ip) as browser:
            token = await csrf_headers(browser)
            # Escaped ASCII, so a test can send what httpx's own encoder cannot.
            return await browser.post(
                path,
                content=jsonlib.dumps(json),
                headers={"content-type": "application/json", **token, **(headers or {})},
            )

    return asyncio.run(send())


def rows(conn: psycopg.Connection, query: str, params: tuple = ()):
    return conn.execute(query, params).fetchall()


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def outbox(conn, template="signup-verify-v1"):
    return [
        row[0]
        for row in rows(
            conn,
            "SELECT payload FROM outbox WHERE payload->>'template' = %s ORDER BY created_at",
            (template,),
        )
    ]


def token_of(payload) -> str:
    return parse_qs(urlsplit(payload["context"]["verify_url"]).query)["token"][0]


def service(conn, **kwargs) -> SignupService:
    return SignupService(conn, Settings(), **kwargs)


def with_service(conn, action, **kwargs):
    """Run a service call on its own connection, as a request does."""

    with (
        psycopg.connect(connection_url(conn), autocommit=True) as own,
        correlation_context("signup-test"),
    ):
        return action(service(own, **kwargs))


def sign_up(email="new@acme.example", **changes) -> None:
    assert post("/api/v1/signup", form(email, **changes)).status_code == 202


def verify_body(token: str, password=PASSWORD, accept_terms=True):
    return {"token": token, "password": password, "accept_terms": accept_terms}


def verify(token: str, ip=IP, **changes):
    return post("/api/v1/signup/verify", verify_body(token, **changes), ip=ip)
