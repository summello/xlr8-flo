"""E19-S03 (SEC-007, SEC-003): the header and cookie gate for the API and the SPA."""

import asyncio
from pathlib import Path

import httpx
import pytest
from starlette.responses import Response

from flo.api.health import ReadinessCache, app, get_readiness_cache, get_readiness_probes
from flo.api.origin_auth import get_origin_settings
from flo.kernel.config import Settings
from flo.kernel.session.csrf import rotate_csrf_cookie
from flo.kernel.session.middleware import SECURITY_HEADERS, set_session_cookie

ROOT = Path(__file__).resolve().parents[4]
REQUIRED = {name.decode(): value.decode() for name, value in SECURITY_HEADERS.items()}


def directives(policy):
    parts = (part.split() for part in policy.split(";"))
    return {part[0]: part[1:] for part in parts if part}


def missing_protections(headers):
    """Every protection absent or weakened; `headers` has lower-case names."""
    found = [
        name
        for name, value in REQUIRED.items()
        if name != "content-security-policy" and headers.get(name) != value
    ]
    policy = directives(headers.get("content-security-policy", ""))
    for name, sources in directives(REQUIRED["content-security-policy"]).items():
        if policy.get(name) != sources:
            found.append(f"content-security-policy {name}")
    scripts = policy.get("script-src", policy.get("default-src", ["'unsafe-inline'"]))
    if "'unsafe-inline'" in scripts:
        found.append("script-src unsafe-inline")
    if any("'unsafe-eval'" in sources for sources in policy.values()):
        found.append("unsafe-eval")
    return found


def pages_headers(text):
    """The `/*` block of a Cloudflare Pages `_headers` file."""
    block = text.split("\n/*\n", 1)[1].split("\n\n", 1)[0]
    pairs = (line.strip().partition(": ") for line in block.splitlines())
    return {name.lower(): value for name, _, value in pairs}


HEADERS_FILE = (ROOT / "apps/web/public/_headers").read_text(encoding="utf-8")


def test_the_spa_headers_file_holds_the_same_protections():
    assert missing_protections(pages_headers(HEADERS_FILE)) == []


@pytest.mark.parametrize(
    "old,new",
    [
        ("  X-Frame-Options: DENY\n", ""),
        ("frame-ancestors 'none'; ", ""),
        ("script-src 'self';", "script-src 'self' 'unsafe-inline';"),
        ("script-src 'self';", "script-src 'self' 'unsafe-eval';"),
        ("max-age=31536000; includeSubDomains", "max-age=0"),
    ],
)
def test_the_header_gate_bites(old, new):
    assert old in HEADERS_FILE
    assert missing_protections(pages_headers(HEADERS_FILE.replace(old, new)))


def test_api_responses_carry_every_protection_including_errors():
    secret = "A" * 43

    async def broken():
        raise RuntimeError("planted")

    app.dependency_overrides[get_origin_settings] = lambda: Settings(ORIGIN_SHARED_SECRET=secret)

    async def scenario():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
            headers = {"X-FLO-Origin-Secret": secret}
            responses = [
                await client.get(path, headers=headers)
                for path in ("/healthz", "/api/v1/imports", "/nothing-here")
            ]
            app.dependency_overrides[get_readiness_probes] = broken
            app.dependency_overrides[get_readiness_cache] = ReadinessCache
            responses.append(await client.get("/readyz", headers=headers))
            return responses

    try:
        responses = asyncio.run(scenario())
    finally:
        for override in (get_origin_settings, get_readiness_probes, get_readiness_cache):
            app.dependency_overrides.pop(override, None)
    assert [response.status_code for response in responses] == [200, 401, 404, 500]
    for response in responses:
        assert missing_protections(response.headers) == []


def test_cookie_flags():
    response = Response()
    set_session_cookie(response, "token")
    rotate_csrf_cookie(response)
    session, csrf = response.headers.getlist("set-cookie")
    for cookie in (session, csrf):
        assert "Secure" in cookie and "SameSite=lax" in cookie and "Path=/" in cookie
    assert session.startswith("__Host-flo_session=") and "HttpOnly" in session
    assert csrf.startswith("flo_csrf=") and "HttpOnly" not in csrf  # the SPA reads it
