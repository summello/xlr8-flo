"""The caller's inbox over real sessions: own rows only, foreign ids are 404."""

import asyncio
from uuid import UUID, uuid4

from flo.api.health import app
from flo.modules.notifications import service
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import (
    member,
    rows,
    tx,
)


def seed(db, user, count=1, prefix="n", org=None):
    with tx(db, org) as scope:
        for i in range(count):
            service.notify(
                db[0],
                scope,
                event="import.finished",
                recipients=[user],
                link=f"/projects/{UUID(int=i)}",
                reference=None,
                context={},
                idempotency_key=f"{prefix}:{i}",
            )
    return [r[0] for r in rows(db, "SELECT id FROM notification ORDER BY created_at,id")]


def test_user_b_cannot_read_or_mark_user_a_and_foreign_tenant_is_404(header_db):
    a = member(header_db, "a@example.test")
    member(header_db, "b@example.test")
    mine = seed(header_db, a)[0]
    foreign_user = member(header_db, "other@example.test", org=header_db[2])
    with tx(header_db, header_db[2]) as scope:
        service.notify(
            header_db[0],
            scope,
            event="import.finished",
            recipients=[foreign_user],
            link="/",
            reference=None,
            context={},
            idempotency_key="f",
        )
    with tx(header_db, header_db[2]):
        foreign = header_db[0].execute("SELECT id FROM notification").fetchone()[0]

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="b@example.test", enroll=False)
            listed = (await browser.get("/api/v1/notifications")).json()
            assert listed["items"] == [] and listed["unread_count"] == 0
            for id in (mine, foreign, uuid4()):
                response = await browser.post(
                    f"/api/v1/notifications/{id}/read", headers=headers(browser, uuid4().hex)
                )
                assert response.status_code == 404
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            ok = await browser.post(
                f"/api/v1/notifications/{mine}/read", headers=headers(browser, uuid4().hex)
            )
            assert ok.status_code == 200 and ok.json()["read_at"] is not None
            assert ok.json()["title"] == "Import Finished"
            again = await browser.post(
                f"/api/v1/notifications/{mine}/read", headers=headers(browser, uuid4().hex)
            )
            assert again.json() == ok.json()
            assert (await browser.get("/api/v1/notifications?unread=true")).json()["items"] == []

    asyncio.run(scenario())


def test_a_suppressed_row_is_404_on_mark_read(header_db):
    a = member(header_db, "a@example.test")
    seed(header_db, a)
    with tx(header_db):
        header_db[0].execute("UPDATE notification SET in_app=false")
        hidden = header_db[0].execute("SELECT id FROM notification").fetchone()[0]

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            response = await browser.post(
                f"/api/v1/notifications/{hidden}/read", headers=headers(browser, uuid4().hex)
            )
            assert response.status_code == 404

    asyncio.run(scenario())


def test_read_all_counts_and_is_idempotent_under_one_key(header_db):
    a = member(header_db, "a@example.test")
    seed(header_db, a, 3)

    async def scenario():
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            assert (await browser.get("/api/v1/notifications")).json()["unread_count"] == 3
            first = await browser.post(
                "/api/v1/notifications/read-all", headers=headers(browser, "same-key")
            )
            replay = await browser.post(
                "/api/v1/notifications/read-all", headers=headers(browser, "same-key")
            )
            assert first.json() == replay.json() == {"marked": 3}
            fresh = await browser.post(
                "/api/v1/notifications/read-all", headers=headers(browser, "other-key")
            )
            assert fresh.json() == {"marked": 0}

    asyncio.run(scenario())


def test_paging_120_rows_returns_each_exactly_once_in_order(header_db):
    a = member(header_db, "a@example.test")
    seed(header_db, a, 120)

    async def scenario():
        seen, cursor = [], None
        async with client(app) as browser:
            await login(browser, email="a@example.test", enroll=False)
            while True:
                url = "/api/v1/notifications?page_size=50" + (f"&cursor={cursor}" if cursor else "")
                page = (await browser.get(url)).json()
                seen += [i["id"] for i in page["items"]]
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            assert (await browser.get("/api/v1/notifications?page_size=51")).status_code == 422
            assert (await browser.get("/api/v1/notifications?page_size=0")).status_code == 422
            assert (await browser.get("/api/v1/notifications?cursor=junk")).status_code == 422
        return seen

    seen = asyncio.run(scenario())
    expected = [
        str(r[0])
        for r in rows(header_db, "SELECT id FROM notification ORDER BY created_at DESC,id DESC")
    ]
    assert len(seen) == 120 and seen == expected
