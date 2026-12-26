"""E30-S09: the 30-day trial, through the production app, a fake Google and real Postgres."""

import asyncio
import importlib.util
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pyotp
import pytest
from pydantic import ValidationError

from flo.api import auth, operator
from flo.api import signup as signup_api
from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.config import Settings
from flo.kernel.errors import ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.outbox.store import OutboxStore, WorkerOutboxStore
from flo.kernel.session.store import SessionStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.org import deletion, plans, signup, suspension, trial
from tests.isolation.sweep_world import ORIGIN_SECRET
from tests.isolation.test_real_sessions import client, headers
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.signup_support import outbox, post, sign_up, token_of, verify
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url, create
from tests.security.test_google_sign_in import (
    CLIENT_ID,
    CLIENT_SECRET,
    FakeGoogle,
    finish,
    link,
    person,
    start,
)

SUB = "1000000000000000001"
PERSON = "person@gmail.com"
NAME = "Ada Admin"
DAY = timedelta(days=1)


class NoStorage:
    def delete(self, key):
        raise AssertionError("nothing should be stored for these tenants")


@pytest.fixture
def world(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    for name, value in {
        "DATABASE_URL": connection_url(conn),
        "MFA_ENCRYPTION_KEY": "A" * 43,
        "ORIGIN_SHARED_SECRET": ORIGIN_SECRET,
        "FLO_IDENTITY_ARGON2_TIME_COST": "1",
        "FLO_IDENTITY_ARGON2_MEMORY_COST_KIB": "8192",
        "FLO_IDENTITY_ARGON2_PARALLELISM": "1",
        "FLO_SIGNUP_ENABLED": "true",
        "FLO_SIGNUP_TERMS_VERSION": "2026-12",
        "FLO_TRIAL_ENABLED": "true",
        "FLO_GOOGLE_SIGN_IN_ENABLED": "true",
        "GOOGLE_CLIENT_ID": CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
        "FLO_LOGIN_THROTTLE_JITTER_MIN_MS": "0",
        "FLO_LOGIN_THROTTLE_JITTER_MAX_MS": "0",
        "FLO_SIGNUP_IP_LIMIT": "1000",
        "FLO_SIGNUP_EMAIL_LIMIT": "100",
        "FLO_SIGNUP_DOMAIN_LIMIT": "1000",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(signup_api, "_SIGNUP_MIN_SECONDS", 0.0)
    monkeypatch.setattr(trial, "create_storage", lambda settings: NoStorage())
    google = FakeGoogle()
    google.claims = {"name": NAME}
    app.dependency_overrides[require_origin_secret] = lambda: None
    app.dependency_overrides[auth.get_google_requester] = lambda: google
    app.middleware_stack = None
    yield conn, google
    app.dependency_overrides.clear()
    app.middleware_stack = None


def run(scenario):
    return asyncio.run(scenario())


def one(conn, query, *params):
    return conn.execute(query, params).fetchone()[0]


def who(google, sub=SUB, email=PERSON, **claims):
    google.claims = {"sub": sub, "email": email, "name": NAME} | claims


async def callback(browser, google, **extra):
    state = (await start(browser, google, "trial"))["state"]
    return await finish(browser, state, **extra)


async def company_step(browser, company="Acme Works", accept=True):
    return await browser.post(
        "/api/v1/signup/google",
        json={"company": company, "accept_terms": accept},
        headers=headers(browser),
    )


async def google_trial(browser, google, **claims):
    if claims:
        who(google, **claims)
    assert await callback(browser, google) == "/sign-up/company"
    response = await company_step(browser)
    assert response.status_code == 204, response.text


def make_google_trial(google, **claims):
    async def scenario():
        async with client(app) as browser:
            await google_trial(browser, google, **claims)

    run(scenario)


async def enrol(browser):
    enrolled = await browser.post("/api/v1/auth/mfa/enroll", json={}, headers=headers(browser))
    assert enrolled.status_code == 200, enrolled.text
    code = pyotp.TOTP(enrolled.json()["secret"]).now()
    confirmed = await browser.post(
        "/api/v1/auth/mfa/confirm", json={"code": code}, headers=headers(browser)
    )
    assert confirmed.status_code == 204, confirmed.text


def email_trial(conn, email="new@acme.example"):
    sign_up(email)
    payloads = outbox(conn)
    return verify(token_of(payloads[-1]))


def org_row(conn, email=PERSON):
    return conn.execute(
        "SELECT c.org_id, c.code, c.plan_code, c.trial_ends_at, c.suspended_at, "
        "c.suspended_by_trial FROM organization_code c JOIN identity_membership m "
        "ON m.org_id = c.org_id JOIN identity i ON i.id = m.identity_id WHERE i.email = %s",
        (email,),
    ).fetchone()


def tenants(conn):
    return (
        one(conn, "SELECT count(*) FROM organization_code"),
        one(conn, "SELECT count(*) FROM identity"),
        one(conn, "SELECT count(*) FROM org_unit"),
        one(conn, "SELECT count(*) FROM trial_claim"),
    )


def move(conn, org_id, **ago):
    """Set the trial end (and, for an ended trial, the suspension start) into the past."""
    ends = datetime.now(UTC) - timedelta(**ago)
    conn.execute(
        "UPDATE organization_code SET trial_ends_at = %s, suspended_at = CASE WHEN "
        "suspended_at IS NULL THEN NULL ELSE %s END WHERE org_id = %s",
        (ends, ends, org_id),
    )
    return ends


def job(conn, now=None):
    with psycopg.connect(connection_url(conn), autocommit=True) as own:
        return trial.run(own, now or datetime.now(UTC), lambda: NoStorage())


def run_tool(conn, function, code, *args):
    with psycopg.connect(connection_url(conn), autocommit=True) as own:
        return function(own, code, *args)


def notices(conn, template):
    return one(conn, "SELECT count(*) FROM outbox WHERE payload->>'template' = %s", template)


def deliver_warning(conn, ago=timedelta(days=15)):
    conn.execute(
        "UPDATE outbox SET state = 'sent', sent_at = %s, provider_message_id = id::text "
        "WHERE payload->>'template' = 'trial-deletion-v1'",
        (datetime.now(UTC) - ago,),
    )


def ended_trial(conn, google, days):
    """A trial that ended `days` ago and was suspended then by the job."""
    make_google_trial(google)
    org_id = org_row(conn)[0]
    move(conn, org_id, days=days)
    assert job(conn).failures == 0
    move(conn, org_id, days=days)  # the job stamped the suspension with today
    return org_id


def alive(conn, org_id):
    return one(conn, "SELECT count(*) FROM tenant_deletion WHERE org_id = %s", org_id) == 0


# -- creating ----------------------------------------------------------------------------


def test_a_google_trial_is_one_tenant_unit_and_administrator_with_mfa_to_enrol(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            assert tenants(conn) == (0, 0, 0, 0)  # only the attempt row exists
            shown = await browser.get("/api/v1/signup/google")
            assert shown.json() == {"email": PERSON, "full_name": NAME}
            assert (await company_step(browser)).status_code == 204
            assert "__Host-flo_google" not in browser.cookies
            blocked = await browser.get("/api/v1/org/units")
            assert blocked.headers["www-authenticate"] == "mfa-enroll"
            assert (await browser.get("/api/v1/signup/google")).status_code == 404

    run(scenario)
    org_id, code, plan, ends_at, suspended_at, flag = org_row(conn)
    assert (plan, suspended_at, flag) == ("trial", None, False)
    assert abs(ends_at - datetime.now(UTC) - 30 * DAY) < timedelta(minutes=1)
    assert tenants(conn) == (1, 1, 1, 1)
    assert conn.execute("SELECT code, name, kind FROM org_unit").fetchone() == (
        "MAIN",
        "Acme Works",
        "bu",
    )
    admin, password, display = conn.execute(
        "SELECT id, password_hash, display_name FROM identity"
    ).fetchone()
    assert password is None and display == NAME
    assert one(conn, "SELECT count(*) FROM workflow_definition") == 0
    actors = dict(
        conn.execute(
            "SELECT action, actor_id FROM audit_log WHERE action IN "
            "('org.bootstrap', 'org_unit.create')"
        ).fetchall()
    )
    assert actors == {"org.bootstrap": None, "org_unit.create": admin}
    assert one(conn, "SELECT count(*) FROM audit_log WHERE action='org.self_serve_signup'") == 1
    assert (
        one(
            conn,
            "SELECT count(*) FROM oidc_login WHERE email IS NOT NULL OR subject IS NOT NULL",
        )
        == 0
    )


def test_an_email_trial_has_the_same_shape(world):
    conn, _ = world
    assert email_trial(conn).status_code == 200
    org_id, _, plan, ends_at, _, _ = org_row(conn, "new@acme.example")
    assert plan == "trial"
    assert abs(ends_at - datetime.now(UTC) - 30 * DAY) < timedelta(minutes=1)
    assert tenants(conn) == (1, 1, 1, 1)


def test_the_company_step_answers_only_its_own_browser(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            cookie = browser.cookies["__Host-flo_google"]
            async with client(app) as other:
                await other.get("/api/v1/auth/csrf")
                assert (await other.get("/api/v1/signup/google")).status_code == 404
                assert (await company_step(other)).status_code == 404
            refused = await company_step(browser, company=" ", accept="yes")
            assert refused.status_code == 422
            assert {e["field"] for e in refused.json()["errors"]} == {"company", "accept_terms"}
            conn.execute("UPDATE oidc_login SET expires_at = now() - interval '1 second'")
            assert (await company_step(browser)).status_code == 404
            conn.execute("UPDATE oidc_login SET expires_at = now() + interval '5 minutes'")
            assert (await company_step(browser)).status_code == 204
            browser.cookies.set("__Host-flo_google", cookie)
            assert (await company_step(browser)).status_code == 404

    run(scenario)
    assert tenants(conn) == (1, 1, 1, 1)


@pytest.mark.parametrize("people", [1, 2])
def test_concurrent_company_steps_make_exactly_one_tenant(world, people):
    conn, google = world

    async def prepare():
        cookies = []
        for _ in range(people):
            async with client(app) as browser:
                assert await callback(browser, google) == "/sign-up/company"
                cookies.append(dict(browser.cookies))
        return cookies

    cookies = run(prepare)
    cookies = cookies if people == 2 else cookies * 2

    def send(jar):
        async def scenario():
            async with client(app) as browser:
                for name, value in jar.items():
                    browser.cookies.set(name, value)
                return (await company_step(browser)).status_code

        return asyncio.run(scenario())

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(send, cookies))
    assert statuses == [204, 404 if people == 1 else 409]
    assert tenants(conn) == (1, 1, 1, 1)


@pytest.mark.parametrize("step", ["bootstrap", "claim", "audit", "finish"])
def test_a_failure_before_the_commit_leaves_nothing(world, monkeypatch, step):
    conn, google = world

    def boom(*args, **kwargs):
        raise RuntimeError("planted")

    target = {
        "bootstrap": (signup, "bootstrap"),
        "claim": (signup.SignupService, "_claim"),
        "audit": (signup, "audit_event"),
        "finish": (signup.GoogleSignIn, "finish_trial"),
    }[step]
    monkeypatch.setattr(*target, boom)

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            assert (await company_step(browser)).status_code == 500

    run(scenario)
    assert tenants(conn) == (0, 0, 0, 0)


def test_a_failed_sign_in_keeps_the_trial_and_google_then_opens_it(world, monkeypatch, caplog):
    conn, google = world

    def boom(*args, **kwargs):
        raise RuntimeError("planted secret-ish detail")

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            with monkeypatch.context() as patched:
                patched.setattr(SessionStore, "issue", boom)
                with caplog.at_level(logging.WARNING):
                    response = await company_step(browser)
            assert response.status_code == 409
            assert response.json()["checks"]["problem"] == "sign_in_again"
            assert "__Host-flo_google" not in browser.cookies
            state = (await start(browser, google, "sign_in"))["state"]
            assert await finish(browser, state) == "/"

    run(scenario)
    assert tenants(conn) == (1, 1, 1, 1)
    assert "signup.google_sign_in_failed error=RuntimeError" in caplog.text
    for value in (PERSON, SUB, NAME, "planted"):
        assert value not in caplog.text


# -- every callback answer -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claims", "params", "status", "expected"),
    [
        ({}, {"error": "access_denied"}, 200, "/sign-up?google=cancelled"),
        ({}, {"error": "server_error"}, 200, "/sign-up?google=failed"),
        ({}, {}, 500, "/sign-up?google=down"),
        ({}, {"code": ""}, 200, "/sign-up?google=expired"),
        ({"aud": "someone-else"}, {}, 200, "/sign-up?google=failed"),
        ({"email": "a@work.example", "email_verified": True}, {}, 200, "/sign-up?google=address"),
    ],
)
def test_trial_callback_refusals_create_nothing(world, claims, params, status, expected):
    conn, google = world
    google.claims = {"name": NAME} | claims
    google.status = status

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google, **params) == expected
            assert "__Host-flo_google" not in browser.cookies

    run(scenario)
    assert tenants(conn) == (0, 0, 0, 0)


def test_trial_callback_for_known_people_and_a_lost_row(world):
    conn, google = world
    org = create(conn)
    identity = person(conn, org, PERSON)

    async def scenario(expected):
        async with client(app) as browser:
            assert await callback(browser, google) == expected

    run(lambda: scenario("/sign-in?google=password"))
    conn.execute(
        "UPDATE identity SET status = 'deactivated', deactivated_at = now() WHERE id = %s",
        (identity,),
    )
    run(lambda: scenario("/sign-in?google=password"))
    conn.execute(
        "UPDATE identity SET status = 'active', deactivated_at = NULL WHERE id = %s", (identity,)
    )
    link(conn, identity)
    run(lambda: scenario("/"))  # a linked `sub` simply signs in

    async def lost():
        async with client(app) as browser:
            state = (await start(browser, google, "trial"))["state"]
            conn.execute("DELETE FROM oidc_login")
            assert await finish(browser, state) == "/sign-in?google=failed"

    run(lost)
    assert one(conn, "SELECT count(*) FROM trial_claim") == 0


def test_trials_off_refuses_the_purpose_and_both_routes(world, monkeypatch):
    monkeypatch.setenv("FLO_TRIAL_ENABLED", "false")

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/csrf")
            body = {"purpose": "trial"}
            refused = await browser.post(
                "/api/v1/auth/google/start", json=body, headers=headers(browser)
            )
            assert refused.status_code == 404
            assert (await browser.get("/api/v1/signup/google")).status_code == 404
            assert (await company_step(browser)).status_code == 404
            config = await browser.get("/api/v1/signup/config")
            assert config.json() == {"enabled": True, "trial": None}

    run(scenario)


@pytest.mark.parametrize("flag", ["FLO_TRIAL_ENABLED", "FLO_GOOGLE_SIGN_IN_ENABLED"])
def test_a_flag_switched_off_mid_way_stops_a_live_attempt(world, monkeypatch, flag):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            assert (await browser.get("/api/v1/signup/google")).status_code == 200
            with monkeypatch.context() as off:
                off.setenv(flag, "false")
                assert (await browser.get("/api/v1/signup/google")).status_code == 404
                assert (await company_step(browser)).status_code == 404
            assert tenants(conn) == (0, 0, 0, 0)
            # The attempt itself was fine all along.
            assert (await company_step(browser)).status_code == 204

    run(scenario)


def test_trials_switched_off_before_google_answers_keep_no_person(world, monkeypatch):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            state = (await start(browser, google, "trial"))["state"]
            monkeypatch.setenv("FLO_TRIAL_ENABLED", "false")
            assert await finish(browser, state) == "/sign-up?google=failed"

    run(scenario)
    assert conn.execute("SELECT subject, email, full_name FROM oidc_login").fetchall() == [
        (None, None, None)
    ]
    assert tenants(conn) == (0, 0, 0, 0)


def test_the_offer_and_the_signed_in_view_show_the_limits(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            config = await browser.get("/api/v1/signup/config")
            assert config.json()["trial"] == {
                "days": 30,
                "users": 3,
                "projects": 10,
                "storage_bytes": 100_000_000,
            }
            await google_trial(browser, google)
            await enrol(browser)
            me = (await browser.get("/api/v1/auth/me")).json()["organization"]["trial"]
            assert me["ended"] is False
            assert me["limits"] == {
                "users": 3,
                "projects": 10,
                "storage_bytes": 100_000_000,
                "monthly_emails": 100,
            }
            assert (
                datetime.fromisoformat(me["delete_not_before"])
                - datetime.fromisoformat(me["ends_at"])
                == 90 * DAY
            )

    run(scenario)


def test_two_trials_cannot_see_each_others_records(world):
    conn, google = world

    async def scenario():
        async with client(app) as first, client(app) as second:
            await google_trial(first, google)
            await enrol(first)
            who(google, sub="2000000000000000002", email="other@gmail.com")
            await google_trial(second, google)
            await enrol(second)
            a_org, b_org = org_row(conn)[0], org_row(conn, "other@gmail.com")[0]
            a_unit = one(conn, "SELECT id FROM org_unit WHERE org_id = %s", a_org)
            a_user = one(conn, "SELECT id FROM identity WHERE email = %s", PERSON)
            units = (await second.get("/api/v1/org/units")).json()["rows"]
            assert [unit["id"] for unit in units] != [str(a_unit)] and len(units) == 1
            assert (await second.get(f"/api/v1/org/units/{a_unit}")).status_code == 404
            foreign = await second.get(f"/api/v1/admin/users/{a_user}/effective-access")
            assert foreign.status_code == 404
            assert a_org != b_org
            b_unit = one(conn, "SELECT id FROM org_unit WHERE org_id = %s", b_org)
            b_user = one(conn, "SELECT id FROM identity WHERE email = %s", "other@gmail.com")
            for org_id, user, name in (
                (a_org, a_user, "Alder Pumps"),
                (b_org, b_user, "Birch Pumps"),
            ):
                conn.execute(
                    "INSERT INTO vendor(id,org_id,number,trading_name,legal_name,availability,"
                    "created_by) VALUES (%s,%s,'V-000001',%s,%s,'global',%s)",
                    (uuid4(), org_id, name, name, user),
                )
            for browser, mine, other, own_unit, other_unit in (
                (first, "Alder", "Birch", a_unit, b_unit),
                (second, "Birch", "Alder", b_unit, a_unit),
            ):
                for url in ("/api/v1/vendors", "/api/v1/search?q=Pumps"):
                    found = await browser.get(url)
                    assert found.status_code == 200, found.text
                    assert mine in found.text and other not in found.text, url
                answers = []
                for unit in (own_unit, other_unit):
                    answers.append(
                        await browser.post(
                            "/api/v1/reporting/exports",
                            json={"format": "xlsx", "unit_id": str(unit)},
                            headers=headers(browser, uuid4().hex),
                        )
                    )
                assert [a.status_code for a in answers] == [202, 404], answers[0].text
                listed = (await browser.get("/api/v1/reporting/exports")).json()
                assert [row["id"] for row in listed] == [answers[0].json()["id"]]
            settings = Settings()
            with operator._connect(settings) as restricted:
                restricted.execute("SELECT set_config('app.org_id', %s, true)", (str(b_org),))
                seen = {r[0] for r in restricted.execute("SELECT org_id FROM audit_log")}
            assert seen == {b_org}

    run(scenario)


# -- one trial per person ---------------------------------------------------------------------


def delete_trial(conn, org_id, code):
    conn.execute(
        "UPDATE organization_code SET suspended_at = now() - interval '60 days' WHERE org_id = %s",
        (org_id,),
    )
    with psycopg.connect(connection_url(conn), autocommit=True) as own:
        deletion.delete(own, code, "claim test")


@pytest.mark.parametrize("deleted", [False, True])
def test_a_second_trial_is_refused_by_either_path(world, deleted):
    conn, google = world
    make_google_trial(google)
    org_id, code = org_row(conn)[:2]
    if deleted:
        delete_trial(conn, org_id, code)
    else:
        conn.execute("UPDATE identity SET email = 'renamed@invalid.example'")
        conn.execute("DELETE FROM identity_external")
    before = tenants(conn)

    async def again(expected, **claims):
        who(google, **claims)
        async with client(app) as browser:
            assert await callback(browser, google) == expected

    run(lambda: again("/sign-in?google=trial_used"))  # same address and account
    run(lambda: again("/sign-in?google=trial_used", sub="3000000000000000003"))
    run(lambda: again("/sign-in?google=trial_used", email="else@gmail.com"))
    sign_up(PERSON)
    response = verify(token_of(outbox(conn)[-1]))
    assert response.status_code == 400
    assert response.json()["checks"]["problem"] == "verification_link_invalid"
    assert tenants(conn) == before


def test_a_claim_taken_between_callback_and_company_step_burns_the_attempt(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            assert (await asyncio.to_thread(email_trial, conn, PERSON)).status_code == 200
            response = await company_step(browser)
            assert response.status_code == 409
            assert response.json()["checks"]["problem"] == "account_exists"
            assert (await company_step(browser)).status_code == 404

    run(scenario)
    assert tenants(conn) == (1, 1, 1, 1)


def test_a_claim_without_an_account_is_refused_at_the_company_step(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            email_hash, _ = signup._claim_hashes(Settings(), PERSON, SUB)
            conn.execute(
                "INSERT INTO trial_claim VALUES (%s, %s, NULL, now())", (uuid4(), email_hash)
            )
            response = await company_step(browser)
            assert response.status_code == 409
            assert response.json()["checks"]["problem"] == "trial_already_used"

    run(scenario)
    assert one(conn, "SELECT count(*) FROM organization_code") == 0


def test_the_company_step_has_the_signup_limits(world, monkeypatch):
    conn, google = world
    monkeypatch.setenv("FLO_SIGNUP_EMAIL_LIMIT", "1")

    async def scenario():
        async with client(app) as browser:
            assert await callback(browser, google) == "/sign-up/company"
            assert (await company_step(browser, company=" ")).status_code == 422
            over = await company_step(browser)
            assert over.status_code == 429 and over.headers["retry-after"]

    run(scenario)


# -- ending, reminding, converting --------------------------------------------------------


def test_the_job_ends_a_trial_once_and_sends_one_notice_even_when_late(world):
    conn, google = world

    async def scenario():
        async with client(app) as browser:
            await google_trial(browser, google)
            await enrol(browser)
            org_id = org_row(conn)[0]
            move(conn, org_id, days=5)  # the job is five days late
            assert job(conn).failures == 0
            suspended_at = org_row(conn)[4]
            assert suspended_at is not None and org_row(conn)[5] is True
            assert job(conn).failures == 0
            assert org_row(conn)[4] == suspended_at
            assert notices(conn, "trial-ended-v1") == 1
            assert notices(conn, "trial-ending-v1") == 0
            assert one(conn, "SELECT count(*) FROM audit_log WHERE action='org.suspended'") == 1
            write = await browser.post(
                "/api/v1/org/units",
                json={"code": "X", "name": "X", "kind": "bu"},
                headers=headers(browser) | {"Idempotency-Key": str(uuid4())},
            )
            assert write.status_code == 403
            assert write.json()["checks"]["problem"] == "organization_suspended"
            assert (await browser.get("/api/v1/org/units")).status_code == 200
            me = (await browser.get("/api/v1/auth/me")).json()["organization"]
            assert me["trial"]["ended"] is True
            conn.execute("UPDATE organization_code SET suspended_at = now() - interval '31 days'")
            gone = await browser.get("/api/v1/org/units")
            assert gone.json()["checks"]["problem"] == "organization_access_ended"
            assert tenants(conn) == (1, 1, 1, 1)

    run(scenario)


def test_reminders_come_at_seven_and_one_day_and_again_after_an_extension(world):
    conn, google = world
    make_google_trial(google)
    org_id, code = org_row(conn)[:2]
    ends = org_row(conn)[3]
    assert job(conn, ends - 8 * DAY).failures == 0
    assert notices(conn, "trial-ending-v1") == 0
    for before, total in ((7, 1), (6, 1), (1, 2), (0.5, 2)):
        job(conn, ends - before * DAY)
        assert notices(conn, "trial-ending-v1") == total, before
    move(conn, org_id, days=1)
    job(conn)
    assert notices(conn, "trial-ended-v1") == 1
    assert run_tool(conn, trial.extend, code, 5)
    row = org_row(conn)
    assert row[4] is None and row[5] is False
    assert abs(row[3] - datetime.now(UTC) - 5 * DAY) < timedelta(minutes=1)
    job(conn)
    assert notices(conn, "trial-ending-v1") == 3
    assert one(conn, "SELECT count(*) FROM audit_log WHERE action='org.trial_extended'") == 1


def test_converting_keeps_the_data_and_lifts_only_the_trials_suspension(world):
    conn, google = world
    ended_trial(conn, google, 2)
    org_id, code = org_row(conn)[:2]
    before = tenants(conn)
    assert run_tool(conn, trial.convert, code)
    assert org_row(conn)[2:] == ("free", None, None, False)
    assert tenants(conn) == before
    assert one(conn, "SELECT count(*) FROM audit_log WHERE action='org.trial_converted'") == 1
    with pytest.raises(trial.Refused):
        run_tool(conn, trial.convert, code)
    assert run_tool(conn, trial.convert, "NOPE") is False


def test_converting_never_lifts_an_operators_suspension(world):
    conn, google = world
    make_google_trial(google)
    code = org_row(conn)[1]
    run_tool(conn, suspension.suspend, code)
    assert run_tool(conn, trial.convert, code)
    assert org_row(conn)[4] is not None and org_row(conn)[2] == "free"


def test_an_operator_suspension_on_top_of_the_trials_becomes_the_operators(world):
    conn, google = world
    ended_trial(conn, google, 2)
    org_id, code = org_row(conn)[:2]
    started = org_row(conn)[4]
    run_tool(conn, suspension.suspend, code)
    assert org_row(conn)[4] == started and org_row(conn)[5] is False
    assert run_tool(conn, trial.extend, code, 5)
    assert org_row(conn)[4] == started
    assert run_tool(conn, trial.convert, code)
    assert org_row(conn)[4] == started


def test_an_operator_resume_of_a_trials_suspension_is_refused(world, capsys):
    conn, google = world
    ended_trial(conn, google, 2)
    code = org_row(conn)[1]
    before = org_row(conn)
    assert suspension.main(["resume", "--org-code", code]) == 3
    assert "trial extend" in capsys.readouterr().err
    assert org_row(conn) == before
    assert trial.main(["convert", "--org-code", "NOPE"]) == 2
    assert trial.main(["extend", "--org-code", code, "--days", "3"]) == 0
    with pytest.raises(SystemExit):
        trial.main(["extend", "--org-code", code, "--days", "91"])


# -- deleting ------------------------------------------------------------------------------


def test_nothing_is_deleted_before_day_ninety_or_without_a_delivered_warning(world):
    conn, google = world
    org_id = ended_trial(conn, google, 75)
    assert notices(conn, "trial-deletion-v1") == 0
    move(conn, org_id, days=89)
    job(conn)
    assert notices(conn, "trial-deletion-v1") == 1 and alive(conn, org_id)
    deliver_warning(conn)
    job(conn)
    assert alive(conn, org_id), "day 89"


@pytest.mark.parametrize("delivered", [None, timedelta(days=1)])
def test_day_ninety_waits_for_a_warning_delivered_fourteen_days_ago(world, delivered):
    conn, google = world
    org_id = ended_trial(conn, google, 90)
    assert notices(conn, "trial-deletion-v1") == 1  # warned by this run at the latest
    if delivered:
        deliver_warning(conn, delivered)
    assert job(conn).deleted == 0
    assert alive(conn, org_id)


def test_day_ninety_with_a_delivered_warning_deletes_and_completes(world):
    conn, google = world
    org_id = ended_trial(conn, google, 90)
    deliver_warning(conn)
    report = job(conn)
    assert (report.deleted, report.failures) == (1, 0)
    certificate = one(conn, "SELECT certificate FROM tenant_deletion WHERE org_id = %s", org_id)
    assert certificate["completed_at"] is not None
    assert one(conn, "SELECT count(*) FROM organization_code") == 0
    assert one(conn, "SELECT count(*) FROM trial_claim") == 1
    assert job(conn).organizations == 0


@pytest.mark.parametrize("case", ["converted", "extended", "operator", "held", "free"])
def test_other_tenants_are_never_deleted(world, case):
    conn, google = world
    org_id = ended_trial(conn, google, 90)
    code = org_row(conn)[1]
    deliver_warning(conn)
    if case == "converted":
        run_tool(conn, trial.convert, code)
    elif case == "extended":
        run_tool(conn, trial.extend, code, 1)
    elif case == "operator":
        run_tool(conn, suspension.suspend, code)
    elif case == "held":
        deletion.hold(conn, code, "case 42")
    else:
        conn.execute("UPDATE organization_code SET plan_code = 'free'")
    assert job(conn).deleted == 0
    # And when the plan, flag or hold changed after the job listed the tenant.
    with (
        psycopg.connect(connection_url(conn), autocommit=True) as own,
        correlation_context("trials"),
    ):
        assert trial._tenant(own, org_id, datetime.now(UTC), True) is False
    assert alive(conn, org_id)


def test_a_held_trial_gets_no_deletion_warning(world):
    conn, google = world
    org_id = ended_trial(conn, google, 75)
    deletion.hold(conn, org_row(conn)[1], "case 42")
    move(conn, org_id, days=80)
    assert job(conn).failures == 0
    assert notices(conn, "trial-deletion-v1") == 0


def test_a_run_deletes_only_so_many_and_the_rest_wait(world, monkeypatch):
    conn, google = world
    first = ended_trial(conn, google, 90)
    make_google_trial(google, sub="second", email="second@gmail.com")
    second = org_row(conn, "second@gmail.com")[0]
    for _ in range(2):  # suspended by the job, then warned by it
        move(conn, second, days=90)
        assert job(conn).failures == 0
    deliver_warning(conn)
    monkeypatch.setattr(trial, "_PER_RUN", 1)
    assert job(conn).deleted == 1
    assert [alive(conn, first), alive(conn, second)].count(True) == 1
    assert job(conn).deleted == 1


def test_a_failing_tenant_leaves_no_address_in_the_log(world, monkeypatch, caplog):
    conn, google = world
    make_google_trial(google)
    move(conn, org_row(conn)[0], days=1)
    conn.execute(
        "ALTER TABLE outbox ADD CONSTRAINT planted CHECK (payload->>'to' IS NULL) NOT VALID"
    )
    assert job(conn).failures == 1

    def resume(connection, storage, org_id):
        raise RuntimeError(PERSON)

    monkeypatch.setattr(trial, "_unfinished", lambda connection, now: [uuid4()])
    monkeypatch.setattr(trial.deletion, "resume", resume)
    assert job(conn).failures == 2
    assert "trial.job_failed" in caplog.text and "trial.deletion_unfinished" in caplog.text
    assert PERSON not in caplog.text


def test_an_unfinished_deletion_is_finished_after_an_hour(world):
    conn, google = world
    org_id = ended_trial(conn, google, 90)
    delete_trial(conn, org_id, org_row(conn)[1])
    conn.execute("UPDATE tenant_deletion SET deleted_at = now() - interval '2 hours'")
    assert job(conn).failures == 0
    certificate = one(conn, "SELECT certificate FROM tenant_deletion")
    assert certificate["completed_at"] is not None


def test_deletions_that_keep_failing_do_not_hold_up_the_rest(world, monkeypatch):
    conn, _ = world
    waiting = [uuid4() for _ in range(12)]
    tried = []

    def resume(connection, storage, org_id):
        tried.append(org_id)
        if org_id in waiting[:5]:
            raise RuntimeError("storage refuses")

    monkeypatch.setattr(trial, "_unfinished", lambda connection, now: waiting)
    monkeypatch.setattr(trial.deletion, "resume", resume)
    assert job(conn).failures == 5
    assert tried == waiting[:10]  # five failures, then five finished


@pytest.mark.parametrize("first", ["convert", "delete"])
def test_converting_and_deleting_at_once_has_one_winner(world, first, monkeypatch):
    conn, google = world
    org_id = ended_trial(conn, google, 90)
    code = org_row(conn)[1]
    deliver_warning(conn)
    before = tenants(conn)
    with psycopg.connect(connection_url(conn), autocommit=True) as holder:
        with ThreadPoolExecutor(max_workers=2) as pool:
            with holder.transaction():
                holder.execute(
                    "SELECT 1 FROM organization_code WHERE org_id = %s FOR UPDATE", (org_id,)
                )
                actions = {
                    "convert": lambda: run_tool(conn, trial.convert, code),
                    "delete": lambda: job(conn),
                }
                winner = pool.submit(actions.pop(first))
                wait_for_waiters(conn, 1)
                loser = pool.submit(actions.popitem()[1])
                wait_for_waiters(conn, 2)
            winner.result(timeout=30)
            loser.result(timeout=30)
    if first == "convert":
        assert alive(conn, org_id) and org_row(conn)[2] == "free"
        assert tenants(conn) == before
    else:
        assert not alive(conn, org_id)
        assert run_tool(conn, trial.convert, code) is False


def wait_for_waiters(conn, count):
    for _ in range(500):
        waiting = one(
            conn,
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock'",
        )
        if waiting >= count:
            return
        conn.execute("SELECT pg_sleep(0.02)")
    raise AssertionError("the lock was never contended")


def test_the_job_ends_warns_and_deletes_on_the_restricted_login(world):
    """Through the internal route, whose connection is the application's own (NOBYPASSRLS)."""
    conn, google = world
    make_google_trial(google)
    org_id = org_row(conn)[0]

    def tick():
        response = post(
            "/internal/jobs/trials",
            None,
            headers={"X-FLO-Origin-Secret": ORIGIN_SECRET, "Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 200, response.text
        return response.json()

    move(conn, org_id, days=90)
    tick()  # suspends, says it ended, warns
    assert notices(conn, "trial-ended-v1") == 1
    assert notices(conn, "trial-deletion-v1") == 1
    move(conn, org_id, days=90)  # the suspension was stamped today
    deliver_warning(conn)
    assert tick() == {"organizations": 1, "deleted": 1}


def test_the_trial_limits_are_enforced_and_the_notices_still_go(world):
    conn, google = world
    make_google_trial(google)
    org_id = org_row(conn)[0]
    with psycopg.connect(connection_url(conn), autocommit=True) as own:
        for limit, adding in (("users", 3), ("projects", 11), ("storage", 100_000_001)):
            with own.transaction(), pytest.raises(ProblemError) as refused:
                plans.assert_within(own, org_id, limit, adding)
            assert refused.value.checks["problem"] == "plan_limit_reached"
    with correlation_context("limit"), tenant_transaction(conn, Scope(org_id)):
        store = OutboxStore(conn, Scope(org_id))
        for index in range(100):
            store.add_email(
                to="a@example.invalid",
                template="invitation-v1",
                context={},
                idempotency_key=f"used-{index}",
            )
    conn.execute(
        "UPDATE outbox SET state = 'sent', sent_at = now(), provider_message_id = id::text "
        "WHERE org_id = %s",
        (org_id,),
    )
    with correlation_context("limit"), tenant_transaction(conn, Scope(org_id)):
        store = OutboxStore(conn, Scope(org_id))
        wanted = {
            store.add_email(
                to="a@example.invalid",
                template=name,
                context={},
                idempotency_key=name,
            ).id
            for name in ("trial-ending-v1", "trial-ended-v1", "trial-deletion-v1")
        }
        metered = store.add_email(
            to="a@example.invalid",
            template="invitation-v1",
            context={},
            idempotency_key="over",
        ).id
    claimed = set()
    worker = WorkerOutboxStore(conn)
    while True:
        with conn.transaction():
            row = worker.claim(cap=1000, reserve=0)
        if row is None:
            break
        claimed.add(row.id)
    assert wanted <= claimed and metered not in claimed


# -- configuration and migration ----------------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        {"signup_enabled": False},
        {"signup_terms_version": "2026-12-draft"},
        {"mfa_encryption_key": None},
        {"mfa_encryption_key": ""},
    ],
)
def test_the_app_refuses_to_start_with_trials_misconfigured(broken):
    good = {
        "trial_enabled": True,
        "signup_enabled": True,
        "signup_terms_version": "2026-12",
        "mfa_encryption_key": "A" * 43,
    }
    assert Settings(**good).trial_enabled
    with pytest.raises(ValidationError):
        Settings(**good | broken)


def test_the_migration_goes_down_and_up_and_keeps_data(empty_database):
    from flo.kernel.migrate import apply_migrations, discover_migrations

    path = next(MIGRATIONS.glob("*_trial.py"))
    spec = importlib.util.spec_from_file_location("trial_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    apply_migrations(discover_migrations(MIGRATIONS), empty_database)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        create(conn)
        conn.execute("UPDATE organization_code SET plan_code = 'trial'")
        with pytest.raises(psycopg.errors.RaiseException), conn.transaction():
            migration.downgrade(conn)
        conn.execute("UPDATE organization_code SET plan_code = 'free'")
        with conn.transaction():
            migration.downgrade(conn)
        assert one(conn, "SELECT to_regclass('trial_claim') IS NULL")
        with conn.transaction():
            migration.upgrade(conn)
        assert one(conn, "SELECT count(*) FROM organization_code WHERE suspended_by_trial") == 0
        assert one(conn, "SELECT max_users FROM plan WHERE code = 'trial'") == 3
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("UPDATE organization_code SET suspended_by_trial = true")
