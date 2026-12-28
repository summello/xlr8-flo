"""E19-S03 (SEC-010): the fixed window, its keys and which routes it guards."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI

from flo.api.health import app
from flo.kernel import throttle
from flo.kernel.authz import _api_routes
from flo.kernel.errors import install_problem_details
from flo.kernel.throttle import (
    EMAIL_WEBHOOK,
    EXPORTS,
    IMPORTS,
    UPLOADS,
    FixedWindow,
    per_identity,
)

GUARDED = {
    ("POST", "/api/v1/imports"): "imports",
    ("POST", "/api/v1/imports/{id}/commit"): "imports",
    ("GET", "/api/v1/imports/{id}/errors.csv"): "imports",
    ("GET", "/api/v1/reporting/export"): "exports",
    ("POST", "/api/v1/reporting/exports"): "exports",
    ("POST", "/api/v1/organization/export"): "tenant_exports",
    ("GET", "/api/v1/organization/export/{id}/parts/{n}"): "tenant_exports",
    ("POST", "/api/v1/documents/{document_type}/{document_id}/attachments"): "uploads",
    ("POST", "/api/v1/attachments/{id}/versions"): "uploads",
    ("POST", "/api/v1/projects/{project_id}/budget/actuals"): "uploads",
    ("POST", "/api/v1/webhooks/email"): "email_webhook",
    ("POST", "/api/v1/oauth/request"): "assistant_consent",
    ("POST", "/api/v1/oauth/consent"): "assistant_consent",
}


def test_the_limits_are_the_packets():
    windows = (IMPORTS, EXPORTS, UPLOADS, EMAIL_WEBHOOK)
    assert [(w.limit, w.seconds) for w in windows] == [(10, 60), (10, 60), (60, 60), (600, 60)]


def test_exactly_the_named_routes_are_throttled():
    found = {}
    for route in _api_routes(app.routes):
        for dependency in route.dependencies:
            name = getattr(dependency.dependency, "throttle", None)
            if name:
                found.update({(method, route.path): name for method in route.methods})
    assert found == GUARDED


def test_the_check_before_the_body_covers_every_upload_route():
    """E30-S13 P3: a new route on the uploads window must join `_UPLOAD_PATHS`."""
    uploads = {path for (_, path), window in GUARDED.items() if window == "uploads"}
    others = {path for (_, path), window in GUARDED.items() if window != "uploads"}
    assert uploads and all(throttle._UPLOAD_PATHS.match(path) for path in uploads)
    assert not [path for path in others if throttle._UPLOAD_PATHS.match(path)]


def test_window_refuses_over_the_limit_and_recovers():
    now = [0.0]
    window = FixedWindow("t", 2, clock=lambda: now[0])
    assert [window.check("a"), window.check("a")] == [None, None]
    now[0] = 45.5
    assert window.check("a") == 15
    assert window.check("b") is None
    now[0] = 60.0
    assert window.check("a") is None


def test_the_oldest_key_is_evicted_at_the_bound(monkeypatch):
    monkeypatch.setattr(throttle, "MAX_KEYS", 3)
    now = [0.0]
    window = FixedWindow("t", 5, clock=lambda: now[0])
    for key in "abc":
        window.check(key)
    now[0] = 61.0
    window.check("a")  # a new window: now the youngest
    window.check("d")
    assert list(window.windows) == ["c", "a", "d"]


@pytest.mark.parametrize("group", [IMPORTS, EXPORTS, UPLOADS], ids=lambda w: w.name)
def test_another_identity_is_unaffected(monkeypatch, group):
    monkeypatch.setattr(group, "limit", 1)
    monkeypatch.setattr(group, "windows", {})
    probe = FastAPI(dependencies=[Depends(per_identity(group))])
    probe.get("/")(lambda: "ok")
    install_problem_details(probe)

    async def identified(scope, receive, send):
        identity = dict(scope["headers"]).get(b"x-identity", b"").decode()
        scope["state"] = {"session": SimpleNamespace(identity_id=identity)}
        await probe(scope, receive, send)

    async def statuses():
        transport = httpx.ASGITransport(app=identified)
        async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
            return [
                (await client.get("/", headers={"x-identity": who})).status_code
                for who in ("one", "one", "two")
            ]

    assert asyncio.run(statuses()) == [200, 429, 200]
