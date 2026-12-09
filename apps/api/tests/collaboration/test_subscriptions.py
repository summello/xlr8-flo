"""Follow routes, per-role outcomes, self-scoped unfollow and the send-time re-check (COL-009)."""

import asyncio
from uuid import UUID, uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.modules.identity.service import AuthorizationTarget, IdentityAuthorizationService
from tests.collaboration.test_attachments import audits, document
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import rows, tx


def person(db, email, role="auditor"):
    """An active member of org A holding `role` at the organization."""
    user = uuid4()
    db[0].execute(
        "INSERT INTO identity(id,email,password_hash) "
        "SELECT %s,%s,password_hash FROM identity WHERE email='admin@example.test'",
        (user, email),
    )
    db[0].execute(
        "INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (user, db[1])
    )
    regrant(db, user, role)
    return user


def regrant(db, user, role):
    db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], user))
    if role == "record-only":  # record.read but not requisition.view
        auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
        found = (
            db[0]
            .execute("SELECT id FROM role WHERE org_id=%s AND code='record-only'", (db[1],))
            .fetchone()
        )
        if found is None:
            made = auth.create_role("record-only", "Record only")
            auth.grant_permission(made.id, "record.read")
            found = (made.id,)
        auth.grant_role(user, found[0], AuthorizationTarget.organization(db[1]))
        return
    db[0].execute(
        "INSERT INTO user_role(id,org_id,user_id,role_id,scope_type,scope_id) "
        "SELECT gen_random_uuid(),%s,%s,id,'org',%s FROM role WHERE org_id=%s AND code=%s",
        (db[1], user, db[1], db[1], role),
    )


def follow(db, user, req, kind="requisition"):
    with tx(db):
        db[0].execute(
            "INSERT INTO document_subscription(org_id,user_id,document_type,document_id) "
            "VALUES(%s,%s,%s,%s)",
            (db[1], user, kind, req.id),
        )


async def add_note(browser, req, mentions=(), kind="requisition", body="a note"):
    return await browser.post(
        document(req, kind) + "/notes",
        json={"body": body, "visibility": "internal", "mentions": [str(m) for m in mentions]},
        headers=headers(browser, uuid4().hex),
    )


def notices(db, event):
    return {
        r[0]: r[1:]
        for r in rows(
            db,
            "SELECT recipient_id,reference,link,email_pending FROM notification WHERE event=%s",
            (event,),
        )
    }


def count(db, user, req):
    return rows(
        db,
        "SELECT count(*) FROM document_subscription WHERE user_id=%s AND document_id=%s",
        (user, req.id),
    )[0][0]


def test_put_get_delete_lifecycle_and_audits(collaboration_db):
    db, _, req, _, _ = collaboration_db
    url = document(req) + "/subscription"

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await browser.get(url)).json() == {"subscribed": False}
            for _ in range(2):
                put = await browser.put(url, headers=headers(browser, uuid4().hex))
                assert put.status_code == 200 and put.json() == {"subscribed": True}
            assert count(db, db[3], req) == 1
            assert audits(db, "document.subscribe") == 1
            assert (await browser.get(url)).json() == {"subscribed": True}
            gone = await browser.delete(url, headers=headers(browser, uuid4().hex))
            assert gone.status_code == 204 and audits(db, "document.unsubscribe") == 1
            assert (await browser.get(url)).json() == {"subscribed": False}
            again = await browser.delete(url, headers=headers(browser, uuid4().hex))
            assert again.status_code == 404
            unknown = f"/api/v1/documents/nonsense/{req.id}/subscription"
            assert (await browser.get(unknown)).status_code == 404

    asyncio.run(scenario())


def test_get_and_put_outcomes_per_role(collaboration_db):
    db, _, req, _, _ = collaboration_db
    url = document(req) + "/subscription"

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            for role, status in (("auditor", 200), ("record-only", 403), (None, 404)):
                if role is None:
                    db[0].execute(
                        "DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], db[3])
                    )
                else:
                    regrant(db, db[3], role)
                assert (await browser.get(url)).status_code == status, role
                put = await browser.put(url, headers=headers(browser, uuid4().hex))
                assert put.status_code == status, role

    asyncio.run(scenario())


def test_subscription_routes_foreign_tenant_is_404(collaboration_db):
    db, _, req, foreign, _ = collaboration_db
    url = document(foreign) + "/subscription"
    follow(db, db[3], req)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await browser.get(url)).status_code == 404
            assert (
                await browser.put(url, headers=headers(browser, uuid4().hex))
            ).status_code == 404
        async with client(app) as other:
            await login(other, email="second@example.test")
            # org B asks about org A's document id: 404 on every verb, and A's row survives
            mine = document(req) + "/subscription"
            assert (await other.get(mine)).status_code == 404
            assert (await other.put(mine, headers=headers(other, uuid4().hex))).status_code == 404
            assert (
                await other.delete(mine, headers=headers(other, uuid4().hex))
            ).status_code == 404
        assert count(db, db[3], req) == 1

    asyncio.run(scenario())


def test_delete_removes_only_the_callers_row(collaboration_db):
    db, _, req, _, _ = collaboration_db
    other = person(db, "y@example.test")
    follow(db, db[3], req)
    follow(db, other, req)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            url = document(req) + "/subscription"
            assert (
                await browser.delete(url, headers=headers(browser, uuid4().hex))
            ).status_code == 204
        assert (count(db, db[3], req), count(db, other, req)) == (0, 1)

    asyncio.run(scenario())


def test_followers_hear_each_new_note_once_and_the_author_never(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b, c = person(db, "b@example.test"), person(db, "c@example.test")
    for user in (db[3], b, c):
        follow(db, user, req)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, mentions=[c])).status_code == 201

    asyncio.run(scenario())
    assert set(notices(db, "note.added")) == {b}
    assert set(notices(db, "note.mentioned")) == {c}
    assert notices(db, "note.added")[b] == (req.number, f"/requisitions/{req.id}", True)


def test_send_time_recheck_skips_lapsed_access_and_keeps_the_row(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")
    follow(db, b, req)
    regrant(db, b, "record-only")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req)).status_code == 201
            assert notices(db, "note.added") == {} and count(db, b, req) == 1
            regrant(db, b, "auditor")
            assert (await add_note(browser, req)).status_code == 201

    asyncio.run(scenario())
    assert set(notices(db, "note.added")) == {b}


def test_a_removed_member_is_not_notified(collaboration_db):
    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")
    follow(db, b, req)
    db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], b))

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req)).status_code == 201

    asyncio.run(scenario())
    assert notices(db, "note.added") == {}


def test_a_read_guard_failure_is_not_notified(collaboration_db, monkeypatch):
    from dataclasses import replace

    from flo.kernel.errors import ErrorCode, ProblemError
    from flo.modules.collaboration import service as collab

    db, _, req, _, _ = collaboration_db
    b = person(db, "b@example.test")
    follow(db, b, req, "sealed")

    def sealed(conn, scope, id, actor):
        if actor == b:
            raise ProblemError(ErrorCode.FORBIDDEN)

    monkeypatch.setitem(
        collab._ACCESS,
        "sealed",
        replace(collab._ACCESS["requisition"], document_type="sealed", read_guard=sealed),
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await add_note(browser, req, kind="sealed")).status_code == 201

    asyncio.run(scenario())
    assert notices(db, "note.added") == {}


def test_page_and_reference_hooks_match_link_targets(collaboration_db):
    from flo.modules.collaboration import service as collab
    from flo.modules.notifications.catalogue import LINK_TARGETS

    assert {"requisition", "project", "purchase_order", "vendor", "rfq"} <= set(collab._ACCESS)
    for access in collab._ACCESS.values():
        if access.page is not None:
            path = access.page.format(id=UUID(int=1))
            assert any(p.fullmatch(path) for p, _ in LINK_TARGETS), access.document_type
            assert access.reference is not None
    assert collab._ACCESS["requisition"].page == "/requisitions/{id}"
