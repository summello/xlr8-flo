"""The plan lock is released by a commit that runs on the event loop (E18-S04).

So a request waiting for it must not block that loop: another connection holds the lock and only a
task on the loop releases it, once it sees the waiter. A blocked loop is rescued by a timer, and the
test fails.
"""

import asyncio
import json
import threading
from uuid import uuid4

import psycopg

from flo.api.health import app
from flo.kernel.identity.local import build_local_identity_provider
from flo.kernel.logging import correlation_context
from flo.modules.identity.schemas import InvitationAccept
from tests.approvals.test_project_wiring import authenticate
from tests.approvals.test_project_wiring import wiring as wiring  # noqa: F401
from tests.approvals.test_workflow_definitions import workflow_db as workflow_db  # noqa: F401
from tests.budget.test_manual_actuals import PDF, body, fund
from tests.budget.test_manual_actuals import actuals as actuals  # noqa: F401
from tests.collaboration.test_attachments import document, upload
from tests.isolation.test_real_sessions import client, headers
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url, settings
from tests.org.test_plans import DEVICE, invitations, invite
from tests.org.test_plans import tenants as tenants  # noqa: F401
from tests.requisitions.test_header import draft


async def while_locked(conn, org, request):
    released: list[str] = []
    holder = psycopg.connect(connection_url(conn))
    holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{org}:plan",))

    def release(by):
        if not released:
            released.append(by)
            holder.commit()

    async def release_once_awaited():
        watcher = psycopg.connect(connection_url(conn), autocommit=True)
        waiting = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        with watcher:
            while not watcher.execute(waiting).fetchone()[0]:
                await asyncio.sleep(0.02)
        release("loop")

    watching = asyncio.create_task(release_once_awaited())
    rescue = threading.Timer(15, release, ("timer",))
    rescue.start()
    try:
        result = await request
    finally:
        rescue.cancel()
        watching.cancel()
        holder.close()
    assert released == ["loop"], "the event loop was blocked while waiting for the plan lock"
    return result


def test_attachment_upload_and_new_version_wait_off_the_loop(actuals):
    db, row, _ = actuals
    target = draft(db, p=row)

    async def scenario():
        async with client(app) as browser:
            await authenticate(actuals, browser)
            url = document(target) + "/attachments"
            first = await while_locked(db[0], db[1], upload(browser, url))
            assert first.status_code == 201, first.text
            version = f"/api/v1/attachments/{first.json()['id']}/versions"
            second = await while_locked(db[0], db[1], upload(browser, version))
            assert second.status_code == 201, second.text

    asyncio.run(scenario())


def test_manual_actual_evidence_waits_off_the_loop(actuals):
    db, row, _ = actuals
    fund(db, row, "10")

    async def scenario():
        async with client(app) as browser:
            await authenticate(actuals, browser)
            request = browser.post(
                f"/api/v1/projects/{row.id}/budget/actuals",
                files={"file": ("invoice.pdf", PDF, "application/octet-stream")},
                data={"payload": json.dumps(body(amount="1"))},
                headers=headers(browser, uuid4().hex)
                | {"Content-Type": "multipart/form-data; boundary=plan-loop-test"},
            )
            response = await while_locked(db[0], db[1], request)
            assert response.status_code == 201, response.text

    asyncio.run(scenario())


def test_invitation_accept_waits_off_the_loop(tenants):
    conn, org, _ = tenants
    invite(conn, org, "loop@example.test")
    with conn.transaction():
        conn.execute("SELECT set_config('app.org_id', %s, true)", (str(org),))
        payload = conn.execute("SELECT payload FROM outbox").fetchone()[0]
    token = payload["context"]["link"].rsplit("/", 1)[1]

    async def scenario():
        provider = await build_local_identity_provider(conn, settings(conn))
        accept = InvitationAccept(
            full_name="Invitee",
            password="disposable invited test passphrase",
            accepted_terms=True,
        )
        with correlation_context("plan-test"):
            await while_locked(
                conn, org, invitations(conn).accept(token, accept, None, provider, DEVICE)
            )

    asyncio.run(scenario())


def test_accept_never_yields_the_loop_after_inserting_the_identity(tenants, monkeypatch):
    """A second accept of the same email would block the loop on the unique index for good."""
    conn, org, _ = tenants
    invite(conn, org, "order@example.test")
    with conn.transaction():
        conn.execute("SELECT set_config('app.org_id', %s, true)", (str(org),))
        payload = conn.execute("SELECT payload FROM outbox").fetchone()[0]
    token = payload["context"]["link"].rsplit("/", 1)[1]
    service = invitations(conn)
    yielded = threading.Event()
    seen = []
    audit = service._audit

    def record(*args):
        seen.append(yielded.is_set())
        audit(*args)

    monkeypatch.setattr(service, "_audit", record)

    async def scenario():
        real = await build_local_identity_provider(conn, settings(conn))

        class Marking:
            async def create_identity(self, email, password):
                identity = await real.create_identity(email, password)
                asyncio.get_running_loop().call_soon(yielded.set)
                return identity

        accept = InvitationAccept(
            full_name="Invitee",
            password="disposable invited test passphrase",
            accepted_terms=True,
        )
        with correlation_context("plan-test"):
            await service.accept(token, accept, None, Marking(), DEVICE)

    asyncio.run(scenario())
    assert seen == [False], "accept yielded the event loop while holding the new identity row"
