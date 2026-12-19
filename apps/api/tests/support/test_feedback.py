"""In-app feedback (SUP-002): capture, validation, rate limit, tenant isolation, operator read."""

import asyncio
from uuid import uuid4

from flo.api.health import app
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import bootstrap_db as bootstrap_db
from tests.notifications.conftest import empty_database as empty_database
from tests.notifications.conftest import header_db as header_db
from tests.notifications.conftest import member, rows, tx

URL = "/api/v1/feedback"
BODY = {"message": "The grid is slow", "route": "/projects", "correlation_id": "abc-123"}


def post(browser, body):
    return browser.post(URL, json=body, headers=headers(browser, uuid4().hex))


def test_create_stores_session_identity_and_audits_without_text(header_db):
    user = member(header_db, "a@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            assert (await post(browser, BODY)).status_code == 201
            assert (await post(browser, {**BODY, "correlation_id": None})).status_code == 201

    asyncio.run(scenario())
    stored = rows(
        header_db,
        "SELECT org_id, identity_id, route, correlation_id, message FROM feedback "
        "ORDER BY created_at",
    )
    assert stored[0] == (header_db[1], user, "/projects", "abc-123", "The grid is slow")
    assert stored[1][3] is None
    audit = rows(header_db, "SELECT before, after FROM audit_log WHERE action='feedback.create'")
    assert len(audit) == 2 and "slow" not in str(audit)


def test_validation_refuses_body_identity_query_strings_and_long_text(header_db):
    member(header_db, "a@example.test")
    bad = (
        {**BODY, "org_id": str(uuid4())},
        {**BODY, "identity_id": str(uuid4())},
        {**BODY, "route": "/projects?q=acme"},
        {**BODY, "route": "/projects#x"},
        {**BODY, "route": "projects"},
        {**BODY, "message": "x" * 2001},
        {**BODY, "message": ""},
        {**BODY, "correlation_id": "bad id!"},
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            for body in bad:
                assert (await post(browser, body)).status_code == 422, body
            assert (await post(browser, {**BODY, "message": "x" * 2000})).status_code == 201

    asyncio.run(scenario())
    assert rows(header_db, "SELECT count(*) FROM feedback") == [(1,)]


def test_eleventh_in_an_hour_is_429_with_retry_after_per_person(header_db):
    member(header_db, "a@example.test")
    member(header_db, "b@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            for _ in range(10):
                assert (await post(browser, BODY)).status_code == 201
            refused = await post(browser, BODY)
            assert refused.status_code == 429
            assert 3590 <= int(refused.headers["Retry-After"]) <= 3600
        async with client(app) as other:
            await login(other, email="b@example.test", enroll=False)
            assert (await post(other, BODY)).status_code == 201

    asyncio.run(scenario())
    assert rows(header_db, "SELECT count(*) FROM feedback") == [(11,)]


def test_feedback_route_is_tenant_scoped_and_rls_hides_it(header_db):
    member(header_db, "a@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            assert (await post(browser, BODY)).status_code == 201

    asyncio.run(scenario())
    with tx(header_db, header_db[2]):
        assert header_db[0].execute(
            "SELECT count(*) FROM feedback WHERE org_id=%s", (header_db[2],)
        ).fetchone() == (0,)
    assert rows(header_db, "SELECT count(*) FROM feedback") == [(1,)]


def test_internal_feedback_origin_secret_and_no_identity_field(header_db, monkeypatch):
    from flo.api.origin_auth import require_origin_secret

    user_a = member(header_db, "a@example.test")
    user_x = member(header_db, "x@example.test", org=header_db[2])
    for org, user, text in ((header_db[1], user_a, "from A"), (header_db[2], user_x, "from X")):
        with tx(header_db, org):
            header_db[0].execute(
                "INSERT INTO feedback(id,org_id,identity_id,route,message) "
                "VALUES(%s,%s,%s,'/p',%s)",
                (uuid4(), org, user, text),
            )
    app.dependency_overrides.pop(require_origin_secret)
    token = "A" * 32
    monkeypatch.setenv("ORIGIN_SHARED_SECRET", token)

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/sessions", headers={"X-FLO-Origin-Secret": token})
            path = "/internal/feedback"
            assert (await browser.get(path)).status_code == 404
            assert (
                await browser.get(path, headers={"X-FLO-Origin-Secret": "incorrect"})
            ).status_code == 404
            ok = await browser.get(path, headers={"X-FLO-Origin-Secret": token})
            assert ok.status_code == 200, ok.text
            items = ok.json()
            assert {i["message"] for i in items} == {"from A", "from X"}
            assert len({i["org_code"] for i in items}) == 2
            assert all(
                set(i) == {"org_code", "route", "correlation_id", "message", "created_at"}
                for i in items
            )
            future = await browser.get(
                path,
                params={"since": "2999-01-01T00:00:00Z"},
                headers={"X-FLO-Origin-Secret": token},
            )
            assert future.json() == []

    asyncio.run(scenario())
