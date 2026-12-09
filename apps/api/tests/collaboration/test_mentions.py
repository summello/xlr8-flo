"""Mentions: members only, one notice per note, no note text anywhere (COL-009, D-25)."""

import asyncio
import json
from dataclasses import replace
from datetime import date
from uuid import uuid4

import pytest

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.modules.collaboration import service as collab
from flo.modules.notifications import digest
from tests.collaboration.test_attachments import audits
from tests.collaboration.test_subscriptions import add_note, follow, notices, person
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import rows


def test_mention_notifies_with_number_and_link_and_holds_email(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, mentions=[b, b, db[3]])).status_code == 201

    asyncio.run(scenario())
    assert notices(db, "note.mentioned") == {b: (req.number, f"/requisitions/{req.id}", True)}


def test_non_reader_gets_number_and_home_link(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test", "record-only")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, mentions=[b])).status_code == 201

    asyncio.run(scenario())
    assert notices(db, "note.mentioned") == {b: (req.number, "/", True)}


def test_non_members_get_one_identical_422_and_nothing_is_written(collaboration_db):
    db, _, req, _, _ = collaboration_db
    gone = person(db, "gone@example.test")
    db[0].execute(
        "UPDATE identity SET status='deactivated',deactivated_at=now() WHERE id=%s", (gone,)
    )
    foreign = (
        db[0].execute("SELECT id FROM identity WHERE email='second@example.test'").fetchone()[0]
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            bodies = []
            for who in (foreign, uuid4(), gone):
                response = await add_note(browser, req, mentions=[who])
                assert response.status_code == 422
                assert response.json()["checks"]["problem"] == "mention_not_member"
                bodies.append(response.json() | {"instance": None, "correlation_id": None})
            assert bodies[0] == bodies[1] == bodies[2], bodies
            assert (await add_note(browser, req, mentions=[uuid4()] * 21)).status_code == 422

    asyncio.run(scenario())
    assert db[0].execute("SELECT count(*) FROM note").fetchone() == (0,)
    assert notices(db, "note.mentioned") == {}
    assert audits(db, "note.create") == 0


def test_patch_mentions_notify_once_per_note_and_leave_followers_alone(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b, c = person(db, "b@example.test"), person(db, "c@example.test")
    follow(db, b, req)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            note = (await add_note(browser, req)).json()
            before = notices(db, "note.added")
            path = "/api/v1/notes/" + note["id"]
            for version in (1, 2):
                response = await browser.patch(
                    path,
                    json={"body": f"v{version}", "mentions": [str(c)]},
                    headers=headers(browser) | {"If-Match": str(version)},
                )
                assert response.status_code == 200, response.text
            assert notices(db, "note.added") == before

    asyncio.run(scenario())
    assert set(notices(db, "note.mentioned")) == {c}
    assert rows(db, "SELECT count(*) FROM notification WHERE event='note.mentioned'") == [(1,)]
    edit = (
        db[0]
        .execute("SELECT after FROM audit_log WHERE action='note.edit' ORDER BY id LIMIT 1")
        .fetchone()[0]
    )
    assert edit["mentions"] == [str(c)]


def test_audit_without_mentions_keeps_todays_keys(collaboration_db):
    db, _, req, _, _ = collaboration_db

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req)).status_code == 201

    asyncio.run(scenario())
    after = db[0].execute("SELECT after FROM audit_log WHERE action='note.create'").fetchone()[0]
    assert set(after) == {"body", "visibility"}


def test_a_type_with_no_page_links_home_without_a_number(collaboration_db, monkeypatch):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")
    monkeypatch.setitem(
        collab._ACCESS,
        "bare",
        replace(collab._ACCESS["requisition"], document_type="bare", page=None, reference=None),
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, mentions=[b], kind="bare")).status_code == 201

    asyncio.run(scenario())
    assert notices(db, "note.mentioned") == {b: (None, "/", True)}


def test_notices_and_digest_carry_no_note_text_or_author(collaboration_db, monkeypatch):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")
    follow(db, b, req)
    marker = "zq-unique-marker-7781"

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, mentions=[b], body=marker)).status_code == 201

    asyncio.run(scenario())
    digest.run_org(db[0], Scope(db[1]), today=date(2026, 12, 3))
    dump = json.dumps(
        [rows(db, "SELECT * FROM notification")]
        + [db[0].execute("SELECT payload FROM outbox").fetchall()],
        default=str,
    )
    assert marker not in dump and "admin@example.test" not in dump
    assert "notification-digest-v1" in dump


@pytest.mark.parametrize("event", ["note.mentioned", "note.added"])
def test_the_events_allow_no_context(event):
    from flo.modules.notifications.catalogue import BY_NAME

    assert BY_NAME[event].context_keys == frozenset()
