"""E18-S13 P6, P7: a tag write is judged by the document as it is once the tag lock is held."""

import asyncio
import threading
import time

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.service import lock_tags
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
)
from flo.modules.requisitions.schemas import RequisitionPatch
from flo.modules.vendors.schemas import SubmitCreate
from tests.customfields.test_document_tag_routes import hold, put, tags_url
from tests.customfields.test_required_tags_submit import po_one
from tests.isolation.test_real_sessions import client, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import draft, project, svc, unit
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_required_tags import required
from tests.vendors.test_changes import make_actor, ready, status_of
from tests.vendors.test_changes import service as vendor_service
from tests.vendors.test_changes import vdb as vdb


def while_waiting(db, change, write):
    """`change(conn)` runs in an open transaction; it commits only once PostgreSQL shows `write`
    parked on the document's tag lock. Returns the write's response."""
    holding, failures = threading.Event(), []

    def work():
        try:
            with (
                psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
                correlation_context("tag-race"),
            ):
                with conn.transaction():
                    conn.execute("SELECT set_config('app.org_id', %s, true)", (str(db[1]),))
                    change(conn)
                    holding.set()
                    with psycopg.connect(connection_url(db[0]), autocommit=True) as watch:
                        for _ in range(200):
                            if watch.execute(
                                "SELECT count(*) FROM pg_locks WHERE locktype='advisory' "
                                "AND NOT granted AND database=(SELECT oid FROM pg_database "
                                "WHERE datname=current_database())"
                            ).fetchone()[0]:
                                return
                            time.sleep(0.05)
                    raise AssertionError("the tag write never waited on the tag lock")
        except BaseException as exc:
            failures.append(exc)
            holding.set()

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            thread = threading.Thread(target=work)
            thread.start()
            await asyncio.to_thread(holding.wait, 20)
            response = await write(browser)
            await asyncio.to_thread(thread.join, 20)
            return response

    response = asyncio.run(scenario())
    assert not failures, failures
    return response


def test_an_empty_write_still_needs_read_permission(header_db):
    db = header_db
    row = draft(db)
    required(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            hold(db, "requisition.edit")
            assert (await browser.get(tags_url(row, "requisition"))).status_code == 403
            assert (await put(browser, row, {}, "requisition")).status_code == 403
            hold(db, "requisition.edit", "requisition.view")
            assert (await put(browser, row, {}, "requisition")).status_code == 200

    asyncio.run(scenario())


def test_a_requisition_moved_while_the_write_waits_is_judged_in_its_new_project(header_db):
    db = header_db
    shared = unit(db, "SHARED")
    old, new = project(db, shared), project(db, shared)
    row = draft(db, p=old)
    group, tag_id = required(db)
    db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], db[3]))
    auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    role = auth.create_role("old-only", "Old project only")
    for permission in ("record.read", "requisition.edit", "requisition.view"):
        auth.grant_permission(role.id, permission)
    auth.grant_role(db[3], role.id, AuthorizationTarget(ScopeType.PROJECT, old.id))

    def move(conn):
        mover = svc(db)
        mover.connection = mover.repo.connection = conn
        mover.update(row.id, RequisitionPatch(project_id=new.id), "1", lambda _: True)

    async def write(browser):
        return await put(browser, row, {str(group): [str(tag_id)]}, "requisition")

    assert while_waiting(db, move, write).status_code == 403
    assert db[0].execute("SELECT count(*) FROM document_tag").fetchone() == (0,)


def test_a_purchase_order_submitted_while_the_write_waits_needs_the_later_permission(lifecycle_db):
    db, _ = lifecycle_db
    po = po_one(db)
    group, tag_id = required(db, kind="purchase_order")
    hold(db, "purchase_order.view", "purchase_order.create")

    def submit(conn):
        lock_tags(conn, Scope(db[1]), "purchase_order", po.id)  # as the submit guard does
        conn.execute("UPDATE purchase_order SET status='approval_pending' WHERE id=%s", (po.id,))

    async def write(browser):
        return await put(browser, po, {str(group): [str(tag_id)]}, "purchase_order")

    assert while_waiting(db, submit, write).status_code == 403


@pytest.mark.parametrize("held", [("vendor.request", "vendor.view")])
def test_a_requester_tags_their_own_draft_and_submits_it(vdb, held):
    db, _ = vdb
    mine = ready(db, actor=db[3])
    others = ready(db, name="Beta", actor=make_actor(db, list(held)))
    group, tag_id = required(db, kind="vendor")
    chosen = {str(group): [str(tag_id)]}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            hold(db, *held)
            assert (await put(browser, others, chosen, "vendor")).status_code == 403
            options = await browser.get(tags_url(mine, "vendor") + "/options")
            assert options.json()["can_edit"] is True
            done = await put(browser, mine, chosen, "vendor")
            assert done.status_code == 200, done.text
            await asyncio.to_thread(
                lambda: vendor_service(db, db[3]).submit(mine.id, SubmitCreate())
            )
            assert status_of(db, mine.id) == "pending_approval"
            assert (await put(browser, mine, chosen, "vendor")).status_code == 403

    asyncio.run(scenario())
