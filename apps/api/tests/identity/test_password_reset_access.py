"""E30-S16: a browser that already holds a session can still reset a password."""

import asyncio
from uuid import uuid4

import pytest

from flo.api import auth as auth_api
from flo.kernel.identity.mfa import MfaAccessRequirement, MfaService
from flo.modules.identity.service import add_identity_membership
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.signup_support import client, count, csrf_headers
from tests.org.signup_support import signup_db as signup_db
from tests.org.test_bootstrap import admin_id, create
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

REQUEST = ("/api/v1/auth/reset-request", {"email": "nobody@example.test"})
RESET = ("/api/v1/auth/reset", {"token": "unknown", "password": "another disposable passphrase"})


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(auth_api, "_RESET_REQUEST_MIN_SECONDS", 0.0)


def signed_in(steps):
    """Sign the bootstrap administrator in, then run `steps(browser)`."""

    async def run():
        async with client() as browser:
            login = await browser.post(
                "/api/v1/auth/login",
                json={
                    "email": "admin@example.test",
                    "password": "disposable bootstrap test passphrase",
                },
                headers=await csrf_headers(browser),
            )
            assert login.status_code == 204
            return await steps(browser)

    return asyncio.run(run())


@pytest.mark.parametrize("owes", ["enrollment", "verification", "selection"])
def test_a_half_finished_session_can_still_reset_a_password(signup_db, monkeypatch, owes):
    """Plant: take the two paths off the MFA or the organization-selection allow-list."""
    create(signup_db, "ONE", "admin@example.test")
    if owes == "selection":
        other = create(signup_db, "TWO", "other@example.test")
        add_identity_membership(signup_db, admin_id(signup_db), other.org_id)
        monkeypatch.setattr(MfaService, "access_requirement", lambda *_: MfaAccessRequirement.NONE)
    elif owes == "verification":
        monkeypatch.setattr(
            MfaService, "access_requirement", lambda *_: MfaAccessRequirement.VERIFY
        )

    async def steps(browser):
        headers = await csrf_headers(browser)
        blocked = await browser.get("/api/v1/auth/sessions")
        answers = [await browser.post(p, json=b, headers=headers) for p, b in (REQUEST, RESET)]
        forged = [await browser.post(p, json=b) for p, b in (REQUEST, RESET)]
        return [r.status_code for r in (blocked, *answers, *forged)]

    # half-finished; asked for a link; the token is unknown; then without the CSRF header
    assert signed_in(steps) == [403, 202, 400, 403, 403]


def test_a_reset_by_a_member_stores_no_reply(signup_db, monkeypatch):
    """Plant: take the two paths off IDEMPOTENCY_BYPASS_PATHS."""
    create(signup_db, "ONE", "admin@example.test")
    monkeypatch.setattr(MfaService, "access_requirement", lambda *_: MfaAccessRequirement.NONE)

    async def steps(browser):
        headers = await csrf_headers(browser)
        member = await browser.get("/api/v1/auth/sessions")
        answers = [
            await browser.post(p, json=b, headers=headers | {"Idempotency-Key": str(uuid4())})
            for p, b in (REQUEST, RESET)
        ]
        return [r.status_code for r in (member, *answers)]

    assert signed_in(steps) == [200, 202, 400]
    assert count(signup_db, "idempotency_key") == 0
