"""E30-S08: Sign in with Google against a local fake Google, through the production stack."""

import asyncio
import base64
import hashlib
import importlib.util
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psycopg
import pyotp
import pytest
from pydantic import ValidationError

from flo.api import auth
from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.config import Settings
from flo.kernel.identity import local
from flo.kernel.identity.google import (
    GoogleError,
    GoogleSignIn,
    google_is_authoritative,
)
from flo.kernel.identity.hashing import run_argon2
from flo.kernel.identity.local import build_local_identity_provider
from flo.modules.notifications import service as notifications
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

ROOT = Path(__file__).resolve().parents[4]
CLIENT_ID = "client-id.apps.example.test"
CLIENT_SECRET = "x" * 20
PASSWORD = "disposable bootstrap test passphrase"
CALLBACK = "/api/v1/auth/google/callback"
PERSON = "person@gmail.com"
SUB = "1000000000000000001"


class FakeGoogle:
    """Answers the token endpoint; `claims` override or (with None) remove one claim."""

    def __init__(self):
        self.nonce = ""
        self.claims = {}
        self.status = 200
        self.calls = []

    def __call__(self, url, body, timeout):
        self.calls.append((url, {k: v[0] for k, v in parse_qs(body.decode()).items()}, timeout))
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": SUB,
            "email": PERSON,
            "email_verified": True,
            "nonce": self.nonce,
            "iat": now,
            "exp": now + 3600,
        } | self.claims
        payload = base64.urlsafe_b64encode(
            json.dumps({k: v for k, v in claims.items() if v is not None}).encode()
        ).decode()
        return self.status, json.dumps({"id_token": f"h.{payload.rstrip('=')}.s"}).encode()


@contextmanager
def configured(conn, monkeypatch, *, enabled=True):
    for name, value in {
        "DATABASE_URL": connection_url(conn),
        "MFA_ENCRYPTION_KEY": "A" * 43,
        "FLO_IDENTITY_ARGON2_TIME_COST": "1",
        "FLO_IDENTITY_ARGON2_MEMORY_COST_KIB": "8192",
        "FLO_GOOGLE_SIGN_IN_ENABLED": "true" if enabled else "false",
        "GOOGLE_CLIENT_ID": CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
        "FLO_LOGIN_THROTTLE_JITTER_MIN_MS": "0",
        "FLO_LOGIN_THROTTLE_JITTER_MAX_MS": "0",
    }.items():
        monkeypatch.setenv(name, value)
    google = FakeGoogle()
    app.dependency_overrides[require_origin_secret] = lambda: None
    app.dependency_overrides[auth.get_google_requester] = lambda: google
    app.middleware_stack = None
    try:
        yield google
    finally:
        app.dependency_overrides.clear()
        app.middleware_stack = None


@pytest.fixture
def world(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn)
    with configured(conn, monkeypatch) as google:
        yield conn, google, org


def person(conn, org, email=PERSON, *, sub=None, password=True):
    """An ordinary (unprivileged) member, optionally linked and without a password."""
    provider = asyncio.run(build_local_identity_provider(conn, settings(conn)))
    identity = asyncio.run(provider.create_identity(email, PASSWORD))
    conn.execute(
        "INSERT INTO identity_membership(identity_id, org_id) VALUES (%s,%s)",
        (identity, org.org_id),
    )
    if sub:
        link(conn, identity, sub)
    if not password:
        conn.execute("UPDATE identity SET password_hash = NULL WHERE id = %s", (identity,))
    return identity


def link(conn, identity, sub=SUB):
    conn.execute(
        "INSERT INTO identity_external(id, identity_id, provider, subject) "
        "VALUES (gen_random_uuid(), %s, 'google', %s)",
        (identity, sub),
    )


def count(conn, sql, *params):
    return conn.execute(sql, params).fetchone()[0]


def identities(conn):
    return count(conn, "SELECT count(*) FROM identity")


def sessions(conn):
    return count(conn, "SELECT count(*) FROM auth_session WHERE revoked_at IS NULL")


async def start(browser, google, purpose="sign_in"):
    await browser.get("/api/v1/auth/csrf")
    response = await browser.post(
        "/api/v1/auth/google/start", json={"purpose": purpose}, headers=headers(browser)
    )
    assert response.status_code == 200, response.text
    query = {
        k: v[0] for k, v in parse_qs(urlsplit(response.json()["authorization_url"]).query).items()
    }
    google.nonce = query["nonce"]
    return query


async def finish(browser, state, **extra):
    response = await browser.get(CALLBACK, params={"code": "c-0d3", "state": state, **extra})
    assert response.status_code == 303, response.text
    return response.headers["location"]


async def sign_in(browser, google):
    return await finish(browser, (await start(browser, google))["state"])


def run(scenario):
    asyncio.run(scenario())


def test_linked_sign_in_issues_the_password_session_with_mfa_pending(world):
    conn, google, org = world
    link(conn, admin_id(conn))

    async def scenario():
        async with client(app) as browser:
            query = await start(browser, google)
            assert query["scope"] == "openid email profile"
            assert query["prompt"] == "select_account"
            assert query["code_challenge_method"] == "S256"
            assert query["redirect_uri"] == f"https://xlr8flo.summello.com{CALLBACK}"
            assert await finish(browser, query["state"]) == "/"
            url, body, timeout = google.calls[0]
            assert url == "https://oauth2.googleapis.com/token" and timeout == 10
            assert body["grant_type"] == "authorization_code"
            challenge = hashlib.sha256(body["code_verifier"].encode()).digest()
            assert (
                base64.urlsafe_b64encode(challenge).decode().rstrip("=")
                == (query["code_challenge"])
            )
            # The administrator still has to enrol our own second step.
            blocked = await browser.get("/api/v1/org/units")
            assert blocked.headers["www-authenticate"] == "mfa-enroll"
            assert "__Host-flo_google" not in browser.cookies

    run(scenario)
    assert sessions(conn) == 1
    assert count(conn, "SELECT last_used_at IS NOT NULL FROM identity_external")


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://accounts.google.com.evil.test"},
        {"aud": "another-client"},
        {"nonce": "another-nonce"},
        {"exp": int(time.time()) - 1},
        {"iat": "ahead"},
        {"iat": "old"},
        {"iat": float("nan")},
        {"exp": float("nan")},
        {"sub": "1" * 256},
        {"sub": None},
        "status",
        "google_error",
        "state",
        "no_browser_cookie",
    ],
)
def test_each_refusal_creates_nothing_and_counts_against_the_client(world, claims):
    conn, google, org = world
    person(conn, org, sub=SUB)
    before = identities(conn)

    async def scenario():
        async with client(app) as browser:
            query = await start(browser, google)
            state, extra = query["state"], {}
            if claims == "status":
                google.status = 400
            elif claims == "google_error":
                extra = {"error": "access_denied"}
            elif claims == "state":
                state = "0" * 43
            elif claims == "no_browser_cookie":
                browser.cookies.delete("__Host-flo_google")
            elif claims.get("iat") == "ahead":
                google.claims = {"iat": int(time.time()) + 63}
            elif claims.get("iat") == "old":
                google.claims = {"iat": int(time.time()) - 11 * 60}
            else:
                google.claims = claims
                if claims.get("sub", "") is None:
                    google.claims = {"sub": ""}
            assert await finish(browser, state, **extra) == "/sign-in?google=failed"

    run(scenario)
    assert (sessions(conn), identities(conn)) == (0, before)
    assert count(conn, "SELECT count(*) FROM login_attempt WHERE outcome = 'failed'") == 1


def test_a_row_is_used_once_and_only_in_its_own_browser(world):
    conn, google, org = world
    person(conn, org, sub=SUB)

    async def scenario():
        async with client(app) as browser, client(app) as other:
            query = await start(browser, google)
            await start(other, google)
            google.nonce = query["nonce"]
            # Another browser's cookie neither finishes nor burns the row.
            assert await finish(other, query["state"]) == "/sign-in?google=failed"
            cookie = browser.cookies["__Host-flo_google"]
            assert await finish(browser, query["state"]) == "/"
            browser.cookies.set("__Host-flo_google", cookie, domain="testserver")
            assert await finish(browser, query["state"]) == "/sign-in?google=failed"

    run(scenario)
    assert sessions(conn) == 1


def test_two_callbacks_at_once_exactly_one_wins(world):
    conn, *_ = world
    flo = Settings()
    url, browser_secret = GoogleSignIn(conn, flo).start("sign_in", None)
    state = parse_qs(urlsplit(url).query)["state"][0]

    def consume(_):
        with psycopg.connect(connection_url(conn), autocommit=True) as database:
            try:
                GoogleSignIn(database, flo).consume(state, browser_secret)
            except GoogleError:
                return False
            return True

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(consume, range(4))) == [False, False, False, True]


def test_an_expired_row_is_refused(world):
    conn, *_ = world
    flo = Settings()
    past = datetime.now(UTC) - timedelta(minutes=10, seconds=1)
    url, secret = GoogleSignIn(conn, flo, clock=lambda: past).start("sign_in", None)
    with pytest.raises(GoogleError):
        GoogleSignIn(conn, flo).consume(parse_qs(urlsplit(url).query)["state"][0], secret)


@pytest.mark.parametrize(
    ("email", "verified", "target"),
    [
        (PERSON, True, "password"),
        ("PERSON@Gmail.com", "true", "password"),
        # Google does not vouch for the address: answer as for an unknown one (AUTH-007).
        (PERSON, False, "no_account"),
        ("nobody@gmail.com", True, "no_account"),
    ],
)
def test_an_unlinked_account_is_never_signed_in_or_linked(world, email, verified, target):
    conn, google, org = world
    person(conn, org)
    before = identities(conn)
    google.claims = {"email": email, "email_verified": verified}

    async def scenario():
        async with client(app) as browser:
            assert await sign_in(browser, google) == f"/sign-in?google={target}"

    run(scenario)
    assert (sessions(conn), identities(conn)) == (0, before)
    assert count(conn, "SELECT count(*) FROM identity_external") == 0


@pytest.mark.parametrize(
    ("email", "verified", "hd", "expected"),
    [
        ("a@gmail.com", True, None, True),
        ("a@GMAIL.com", "true", None, True),
        ("a@corp.example", True, "corp.example", True),
        ("a@gmail.com", False, None, False),
        ("a@gmail.com", "false", None, False),
        ("a@gmail.com", 1, None, False),
        ("a@corp.example", True, None, False),
        ("a@corp.example", True, "other.example", False),
        ("a@notgmail.com", True, None, False),
        ("gmail.com", True, None, False),
    ],
)
def test_google_is_authoritative(email, verified, hd, expected):
    assert google_is_authoritative(email, verified, hd) is expected


def test_the_key_is_sub_never_the_address(world):
    conn, google, org = world
    mine = person(conn, org, sub=SUB)

    async def scenario():
        async with client(app) as browser:
            google.claims = {"email": "renamed@gmail.com"}
            assert await sign_in(browser, google) == "/"
            assert (await browser.get("/api/v1/auth/me")).json()["identity_id"] == str(mine)
        async with client(app) as browser:
            google.claims = {"sub": "2"}
            assert await sign_in(browser, google) == "/sign-in?google=password"

    run(scenario)


def test_connect_and_disconnect_need_recent_auth_and_leave_one_audit_and_email_each(world):
    conn, google, org = world
    link_target = "/settings/preferences?google="

    async def scenario():
        async with client(app) as browser:
            assert (await browser.get("/api/v1/auth/google")).json() == {
                "enabled": True,
                "connected": None,
                "has_password": None,
            }
            await login(browser)
            app.state.recent_auth_clock = lambda: datetime.now(UTC) + timedelta(minutes=16)
            try:
                for path, body in (("start", {"purpose": "link"}), ("disconnect", None)):
                    stale = await browser.post(
                        f"/api/v1/auth/google/{path}", json=body, headers=headers(browser, path)
                    )
                    assert stale.headers["www-authenticate"] == "step-up", stale.text
            finally:
                del app.state.recent_auth_clock
            query = await start(browser, google, "link")
            assert await finish(browser, query["state"]) == f"{link_target}connected"
            query = await start(browser, google, "link")  # the same link again: no new evidence
            assert await finish(browser, query["state"]) == f"{link_target}connected"
            assert (await browser.get("/api/v1/auth/google")).json()["connected"] is True
            for expected in (204, 404):
                response = await browser.post(
                    "/api/v1/auth/google/disconnect", headers=headers(browser)
                )
                assert response.status_code == expected, response.text

    run(scenario)
    for action in ("identity.google_connect", "identity.google_disconnect"):
        assert count(conn, "SELECT count(*) FROM audit_log WHERE action = %s", action) == 1
    rows = conn.execute(
        "SELECT payload->>'template', payload->>'subject', payload->'context'->>'sign_in_url', "
        "expires_at - created_at, org_id FROM outbox WHERE identity_id IS NOT NULL "
        "ORDER BY created_at"
    ).fetchall()
    assert rows == [
        (
            f"google-{verb}-v1",
            notifications.subject_for(f"security.google_{verb}"),
            "https://xlr8flo.summello.com/sign-in",
            timedelta(days=7),
            None,
        )
        for verb in ("connected", "disconnected")
    ]


def test_a_link_finished_after_the_recent_auth_window_changes_nothing(world):
    conn, google, org = world

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            query = await start(browser, google, "link")
            app.state.recent_auth_clock = lambda: datetime.now(UTC) + timedelta(minutes=16)
            try:
                location = await finish(browser, query["state"])
            finally:
                del app.state.recent_auth_clock
            assert location == "/settings/preferences?google=failed"

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 0
    assert count(conn, "SELECT count(*) FROM audit_log WHERE action LIKE 'identity.google%%'") == 0
    assert count(conn, "SELECT count(*) FROM outbox WHERE identity_id IS NOT NULL") == 0


def test_a_slow_google_does_not_stop_other_requests(world):
    conn, google, org = world
    person(conn, org, sub=SUB)
    asked, answered = threading.Event(), threading.Event()
    in_time = []

    def slow(url, body, timeout):
        asked.set()
        in_time.append(answered.wait(10))
        return google(url, body, timeout)

    app.dependency_overrides[auth.get_google_requester] = lambda: slow

    async def scenario():
        async with client(app) as browser, client(app) as other:
            query = await start(browser, google)
            callback = asyncio.create_task(finish(browser, query["state"]))
            while not (asked.is_set() or callback.done()):
                await asyncio.sleep(0.01)
            assert (await other.get("/api/v1/auth/google")).status_code == 200
            answered.set()
            assert await callback == "/"

    run(scenario)
    assert in_time == [True]


@pytest.mark.parametrize("owes", ["organization", "mfa_code"])
def test_a_half_finished_session_can_still_use_google(world, owes):
    """P12: the MFA verification and organization choice gates let the three routes through."""
    conn, google, org = world
    if owes == "organization":
        email = PERSON
        identity = person(conn, org, sub=SUB)
        second = create(conn, "SECOND", "second@example.test")
        conn.execute(
            "INSERT INTO identity_membership(identity_id, org_id) VALUES (%s,%s)",
            (identity, second.org_id),
        )
    else:
        email = "admin@example.test"
        link(conn, admin_id(conn))

    async def scenario():
        if owes == "mfa_code":
            async with client(app) as enrolled:
                await login(enrolled, email)
        async with client(app) as browser:
            await login(browser, email, enroll=False)
            blocked = await browser.get("/api/v1/org/units")
            assert blocked.status_code == 403, blocked.text
            assert (await browser.get("/api/v1/auth/google")).json() == {
                "enabled": True,
                "connected": None,
                "has_password": None,
            }
            assert await sign_in(browser, google) == "/"

    run(scenario)


def test_a_sub_of_someone_else_fails_the_link(world):
    conn, google, org = world
    person(conn, org, "other@gmail.com", sub=SUB)
    person(conn, org)

    async def scenario():
        async with client(app) as browser:
            await login(browser, PERSON, enroll=False)
            query = await start(browser, google, "link")
            assert await finish(browser, query["state"]) == "/settings/preferences?google=failed"

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 1
    assert count(conn, "SELECT count(*) FROM audit_log WHERE action LIKE 'identity.google%%'") == 0


def test_a_link_started_by_one_person_is_not_finished_by_another(world):
    conn, google, org = world
    person(conn, org)
    person(conn, org, "other@gmail.com")

    async def scenario():
        async with client(app) as browser:
            await login(browser, PERSON, enroll=False)
            query = await start(browser, google, "link")
            await login(browser, "other@gmail.com", enroll=False)  # the same browser
            assert await finish(browser, query["state"]) == "/settings/preferences?google=failed"

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 0


def test_link_needs_a_complete_session_at_both_ends(world):
    conn, google, org = world

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/csrf")
            for signed_in in (False, True):  # then a privileged session with MFA still pending
                if signed_in:
                    await login(browser, enroll=False)
                response = await browser.post(
                    "/api/v1/auth/google/start",
                    json={"purpose": "link"},
                    headers=headers(browser),
                )
                assert response.status_code == 401, response.text
            trial = await browser.post(
                "/api/v1/auth/google/start", json={"purpose": "trial"}, headers=headers(browser)
            )
            assert trial.status_code == 404  # trials are off here
        async with client(app) as browser:
            await login(browser)
            query = await start(browser, google, "link")
            browser.cookies.delete("__Host-flo_session")
            assert await finish(browser, query["state"]) == "/settings/preferences?google=failed"

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 0


def test_disconnect_without_a_password_is_refused(world):
    conn, google, org = world
    person(conn, org, sub=SUB, password=False)

    async def scenario():
        async with client(app) as browser:
            assert await sign_in(browser, google) == "/"
            response = await browser.post(
                "/api/v1/auth/google/disconnect", headers=headers(browser)
            )
            assert response.status_code == 409, response.text
            assert response.json()["checks"] == {"problem": "last_sign_in_method"}

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 1


def test_password_sign_in_without_a_password_is_the_same_refusal(world):
    conn, _, org = world
    person(conn, org, password=False)

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/csrf")
            dummy = "dummy credential used only to equalize authentication work"
            for password in (PASSWORD, dummy):
                response = await browser.post(
                    "/api/v1/auth/login",
                    json={"email": PERSON, "password": password},
                    headers=headers(browser),
                )
                assert response.status_code == 401

    run(scenario)
    assert sessions(conn) == 0


@pytest.mark.parametrize(("minutes", "expected"), [(9, 200), (11, 401)])
def test_enrolment_without_a_password_needs_a_fresh_sign_in(world, minutes, expected):
    conn, google, org = world
    person(conn, org, sub=SUB, password=False)

    async def scenario():
        async with client(app) as browser:
            assert await sign_in(browser, google) == "/"
            app.state.recent_auth_clock = lambda: datetime.now(UTC) + timedelta(minutes=minutes)
            try:
                response = await browser.post(
                    "/api/v1/auth/mfa/enroll", json={}, headers=headers(browser)
                )
            finally:
                del app.state.recent_auth_clock
            assert response.status_code == expected, response.text
            if expected != 200:
                return
            confirmed = await browser.post(
                "/api/v1/auth/mfa/confirm",
                json={"code": pyotp.TOTP(response.json()["secret"]).now()},
                headers=headers(browser, "confirm"),
            )
            assert confirmed.status_code == 204, confirmed.text
            again = await browser.post(
                "/api/v1/auth/mfa/enroll", json={}, headers=headers(browser, "again")
            )
            assert again.status_code == 401  # an active factor

    run(scenario)


@pytest.mark.parametrize("password", [True, False])
def test_has_password_is_told_only_to_a_complete_or_enrolling_session(world, password, monkeypatch):
    """E30-S10 P9, AUTH-007: nothing for no session or for one that owes its second step."""
    conn, google, org = world
    person(conn, org, sub=SUB, password=password)

    hashed = []

    async def counted(*args):
        hashed.append(args)
        return await run_argon2(*args)

    monkeypatch.setattr(local, "run_argon2", counted)

    async def has_password(browser):
        before = len(hashed)
        answer = (await browser.get("/api/v1/auth/google")).json()["has_password"]
        assert len(hashed) == before  # every sign-in page load asks, so it hashes nothing
        return answer

    async def scenario():
        async with client(app) as anonymous:
            assert await has_password(anonymous) is None
        async with client(app) as complete:
            assert await sign_in(complete, google) == "/"
            assert await has_password(complete) is password
        async with client(app) as owes_enrolment:
            await login(owes_enrolment, enroll=False)
            assert await has_password(owes_enrolment) is True
        async with client(app) as enrolled:
            await login(enrolled)
        async with client(app) as owes_code:
            await login(owes_code, enroll=False)
            assert await has_password(owes_code) is None

    run(scenario)
    assert hashed  # signing in with a password did


def test_a_person_with_a_password_cannot_leave_it_out(world):
    conn, _, org = world
    person(conn, org)

    async def scenario():
        async with client(app) as browser:
            await login(browser, PERSON, enroll=False)
            response = await browser.post(
                "/api/v1/auth/mfa/enroll", json={}, headers=headers(browser)
            )
            assert response.status_code == 401

    run(scenario)


def test_switched_off_the_routes_are_404_and_the_reset_email_sets_a_first_password(
    bootstrap_db, monkeypatch
):
    conn = bootstrap_db
    org = create(conn)
    person(conn, org, sub=SUB, password=False)
    replacement = "a first password set through the reset email"

    async def scenario():
        async with client(app) as browser:
            assert (await browser.get("/api/v1/auth/google")).json() == {
                "enabled": False,
                "connected": None,
                "has_password": None,
            }
            for method, path in (("post", "start"), ("post", "disconnect"), ("get", "callback")):
                response = await browser.request(
                    method,
                    f"/api/v1/auth/google/{path}",
                    json={"purpose": "sign_in"} if path == "start" else None,
                    headers=headers(browser),
                )
                assert response.status_code == 404, (path, response.text)
            asked = await browser.post(
                "/api/v1/auth/reset-request", json={"email": PERSON}, headers=headers(browser)
            )
            assert asked.status_code == 202, asked.text
            url = count(conn, "SELECT payload->'context'->>'reset_url' FROM outbox")
            token = parse_qs(urlsplit(url).query)["token"][0]
            reset = await browser.post(
                "/api/v1/auth/reset",
                json={"token": token, "password": replacement},
                headers=headers(browser),
            )
            assert reset.status_code == 204, reset.text
            entered = await browser.post(
                "/api/v1/auth/login",
                json={"email": PERSON, "password": replacement},
                headers=headers(browser),
            )
            assert entered.status_code == 204, entered.text

    with configured(conn, monkeypatch, enabled=False):
        run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 1  # the link survives


def test_no_input_chooses_the_redirect_target(world):
    conn, google, org = world
    person(conn, org, sub=SUB)
    evil = "https://evil.example.test/"
    planted = {name: evil for name in ("next", "return_to", "redirect", "redirect_uri", "continue")}

    async def scenario():
        async with client(app) as browser:
            query = await start(browser, google)
            assert await finish(browser, query["state"], **planted) == "/"
            assert await finish(browser, evil, **planted) == "/sign-in?google=failed"
            # Oversized and repeated input is still a redirect, never a problem document.
            response = await browser.get(f"{CALLBACK}?state=a&state=b&code={'x' * 5000}")
            assert response.headers["location"] == "/sign-in?google=failed"

    run(scenario)


def test_failures_fill_the_login_window_and_leave_no_secret_in_any_log(world, monkeypatch, caplog):
    conn, google, org = world
    monkeypatch.setenv("FLO_LOGIN_CLIENT_MAX_FAILURES", "5")
    person(conn, org, sub=SUB)
    google.claims = {"aud": "another-client"}
    caplog.set_level(logging.DEBUG)

    async def scenario():
        async with client(app) as browser:
            queries = []
            for _ in range(5):
                queries.append(await start(browser, google))
                assert await finish(browser, queries[-1]["state"]) == "/sign-in?google=failed"
            refused = await browser.post(
                "/api/v1/auth/google/start", json={"purpose": "sign_in"}, headers=headers(browser)
            )
            assert refused.status_code == 401
            assert refused.headers["retry-after"] == "900"
            assert await finish(browser, queries[-1]["state"]) == "/sign-in?google=failed"
            return queries

    queries = asyncio.run(scenario())
    assert count(conn, "SELECT count(*) FROM login_attempt WHERE outcome = 'failed'") == 5
    ours = [r.getMessage() for r in caplog.records if r.name == "flo.api.auth"]
    assert ours.count("auth.google_failed check=aud") == 5
    assert ours[-2:] == ["auth.google_failed check=throttled"] * 2
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))
    )
    secrets_seen = [CLIENT_SECRET, PERSON, SUB, "c-0d3"]
    secrets_seen += [q[k] for q in queries for k in ("state", "nonce", "code_challenge")]
    assert not [value for value in secrets_seen if value in logged]


def test_the_access_log_drops_the_callback_query():
    for path, kept in ((f"{CALLBACK}?code=abc&state=def", CALLBACK), ("/api/v1/x?a=1", None)):
        record = logging.LogRecord(
            "uvicorn.access", 20, "", 0, '%s "%s %s HTTP/%s" %d',
            ("127.0.0.1", "GET", path, "1.1", 303), None,
        )  # fmt: skip
        assert logging.getLogger("uvicorn.access").filter(record)
        assert record.args[2] == (kept or path)


@pytest.mark.parametrize("days_ago", [1, 60], ids=["suspended", "ended"])
def test_a_member_of_a_suspended_or_ended_organization_can_sign_in_and_disconnect(world, days_ago):
    conn, google, org = world
    person(conn, org, sub=SUB)

    async def scenario():
        async with client(app) as browser:
            assert await sign_in(browser, google) == "/"
            conn.execute(
                "UPDATE organization_code SET suspended_at = now() - make_interval(days => %s), "
                "suspension_grace_days = 30 WHERE org_id = %s",
                (days_ago, org.org_id),
            )
            assert (await browser.get("/api/v1/auth/google")).status_code == 200
            assert await sign_in(browser, google) == "/"
            gone = await browser.post("/api/v1/auth/google/disconnect", headers=headers(browser))
            assert gone.status_code == 204, gone.text

    run(scenario)
    assert count(conn, "SELECT count(*) FROM identity_external") == 0


def test_the_app_refuses_to_start_without_credentials(monkeypatch):
    monkeypatch.setenv("FLO_GOOGLE_SIGN_IN_ENABLED", "true")
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", CLIENT_SECRET)
    with pytest.raises(ValidationError, match="GOOGLE_CLIENT_ID"):
        Settings()
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    with pytest.raises(ValidationError, match="GOOGLE_CLIENT_SECRET"):
        Settings()


def test_the_deploy_names_the_google_secrets_only_when_enabled():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    step = workflow.split("- name: Deploy API by immutable digest")[1].split("- name:")[0]
    guarded = step.split('if [ "$FLO_GOOGLE_SIGN_IN_ENABLED" = "true" ]; then')[1].split("fi\n")[0]
    for name in ("flo-google-client-id", "flo-google-client-secret"):
        assert name in guarded
        assert workflow.count(name) == 1
    assert 'flo-neon-api-key:latest"${google_secrets}"' in step
    assert "FLO_GOOGLE_SIGN_IN_ENABLED=${FLO_GOOGLE_SIGN_IN_ENABLED}" in step
    assert "vars.FLO_GOOGLE_SIGN_IN_ENABLED || 'false'" in workflow


def test_migration_down_and_up_keeps_hashes_and_refuses_without_a_password(bootstrap_db):
    conn = bootstrap_db
    org = create(conn)
    path = next((ROOT / "migrations").glob("*_google_sign_in.py"))
    spec = importlib.util.spec_from_file_location("google_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    hashes = "SELECT id, password_hash FROM identity ORDER BY id"
    before = conn.execute(hashes).fetchall()
    migration.downgrade(conn)
    assert count(conn, "SELECT to_regclass('identity_external') IS NULL")
    assert conn.execute(hashes).fetchall() == before
    migration.upgrade(conn)
    assert conn.execute(hashes).fetchall() == before
    person(conn, org, password=False)
    with pytest.raises(psycopg.errors.RaiseException, match="no password"):
        migration.downgrade(conn)
    assert count(conn, "SELECT to_regclass('identity_external') IS NOT NULL")
