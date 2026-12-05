"""Per-event preferences: defaults, persistence, locked and unoffered channels, audit."""

import asyncio
from uuid import uuid4

from flo.api.health import app
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import (
    member,
    rows,
    tx,
)


def rows_for(db, org):
    with tx(db, org):
        return (
            db[0]
            .execute("SELECT count(*) FROM notification_preference WHERE org_id=%s", (org,))
            .fetchall()
        )


URL = "/api/v1/me/notification-preferences"


def put(browser, event, body):
    return browser.put(f"{URL}/{event}", json=body, headers=headers(browser, uuid4().hex))


def test_list_defaults_put_persists_and_audits(header_db):
    member(header_db, "a@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            listed = (await browser.get(URL)).json()["items"]
            assert len(listed) == 10 and listed[0]["event"] == "approval.outcome"
            by = {i["event"]: i for i in listed}
            assert (by["approval.outcome"]["in_app"], by["approval.outcome"]["email"]) == (
                True,
                True,
            )
            assert (by["project.risk_high"]["in_app"], by["project.risk_high"]["email"]) == (
                True,
                False,
            )
            assert by["security.password_reset"]["locked"] is True
            changed = await put(browser, "approval.outcome", {"in_app": True, "email": False})
            assert changed.status_code == 200 and changed.json()["email"] is False
            again = await put(browser, "approval.outcome", {"in_app": True, "email": False})
            assert again.status_code == 200
            after = {i["event"]: i for i in (await browser.get(URL)).json()["items"]}
            assert after["approval.outcome"]["email"] is False

    asyncio.run(scenario())
    audit = rows(
        header_db, "SELECT count(*) FROM audit_log WHERE action='notification.preference.set'"
    )
    assert audit == [(2,)]


def test_locked_unoffered_and_unknown_are_refused(header_db):
    member(header_db, "a@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            locked = await put(
                browser, "security.password_reset", {"in_app": False, "email": False}
            )
            assert locked.status_code == 422 and locked.json()["checks"]["problem"] == (
                "mandatory_notice"
            )
            unoffered = await put(browser, "project.risk_high", {"in_app": True, "email": True})
            body = unoffered.json()
            assert unoffered.status_code == 422
            assert body["checks"]["problem"] == "channel_not_offered"
            assert body["errors"][0]["field"] == "email"
            assert (await put(browser, "nope", {"in_app": True, "email": False})).status_code == 404

    asyncio.run(scenario())
    assert rows(header_db, "SELECT count(*) FROM notification_preference") == [(0,)]


def test_preferences_are_per_user_and_never_cross_tenant(header_db):
    member(header_db, "a@example.test")
    member(header_db, "x@example.test", org=header_db[2])
    member(header_db, "b@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            await put(browser, "import.failed", {"in_app": False, "email": False})
        async with client(app) as browser:
            await login(browser, email="b@example.test", enroll=False)
            by = {i["event"]: i for i in (await browser.get(URL)).json()["items"]}
            assert by["import.failed"]["in_app"] is True

    asyncio.run(scenario())
    assert rows_for(header_db, header_db[2]) == [(0,)]
    assert rows_for(header_db, header_db[1]) == [(1,)]
