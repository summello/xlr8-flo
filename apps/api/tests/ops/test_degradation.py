"""E19-S06 P8, OPS-004: at a limit the application queues or carries on; it does not fail."""

import asyncio

import psycopg

from flo.api.health import app
from flo.api.internal import QUOTA_POLICIES
from flo.kernel.outbox.store import WorkerOutboxStore
from flo.modules.ops import quota
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.test_digest import claim_all, queue, sent_rows
from tests.ops.test_quota_state import reading
from tests.org.test_bootstrap import connection_url
from tests.purchasing.test_issue import run
from tests.purchasing.test_po_approval import decide_po, one, status, submit
from tests.reporting.test_background_export import EXPORTS, grant_admin
from tests.reporting.test_drill import tree as tree
from tests.reporting.test_row_authorization import world as world
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import draft
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lines import lines_db as lines_db
from tests.sourcing.test_rfq import sql


def everything_at_the_trigger(db):
    """Step 100 everywhere: the graduation trigger is met, the plan limit is not."""
    with psycopg.connect(connection_url(db[0]), autocommit=True) as connection:
        for metric, policy in QUOTA_POLICIES.items():
            assert quota.record(connection, reading(metric, policy.trigger)).step == 100


def age_sent(db):
    """The 24-hour window moves on: earlier sends stop counting."""
    db[0].execute("UPDATE outbox SET sent_at = now() - interval '25 hours' WHERE state = 'sent'")


def states(db):
    return dict(
        db[0]
        .execute("SELECT idempotency_key, state FROM outbox WHERE idempotency_key IN ('t', 'd')")
        .fetchall()
    )


def test_email_queues_in_the_reserve_band_and_at_the_cap_and_sends_later(header_db):
    everything_at_the_trigger(header_db)
    sent_rows(header_db, 10)
    queue(header_db)
    assert claim_all(header_db) == ["w"]  # at the cap every email is held
    assert states(header_db) == {"t": "pending", "d": "pending"}
    age_sent(header_db)
    sent_rows(header_db, 7)  # the reserve band: the transactional send goes, the digest waits
    with header_db[0].transaction():
        assert WorkerOutboxStore(header_db[0]).claim(10, 3).idempotency_key == "t"
    assert states(header_db)["d"] == "pending"
    age_sent(header_db)
    assert claim_all(header_db) == ["d"]


def test_a_request_that_queues_email_at_the_cap_still_succeeds(header_db):
    everything_at_the_trigger(header_db)
    sent_rows(header_db, 100)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            made = await browser.post(
                "/api/v1/invitations",
                json={
                    "email": "new@example.test",
                    "role_code": "executive-viewer",
                    "scope_type": "org",
                },
                headers=headers(browser, "invite-at-cap"),
            )
            assert made.status_code == 201, made.text

    asyncio.run(scenario())
    queued = header_db[0].execute(
        "SELECT state FROM outbox WHERE topic='email' AND state <> 'sent'"
    )
    assert queued.fetchall() == [("pending",)]


def test_a_report_export_is_accepted_as_a_queued_job_at_every_step(tree):
    everything_at_the_trigger(tree.db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            grant_admin(tree)
            return await browser.post(
                EXPORTS, headers=headers(browser, "export-at-cap"), json={"format": "html"}
            )

    response = asyncio.run(scenario())
    assert response.status_code == 202, response.text
    assert sql(tree.db, "SELECT status FROM report_export") == [("queued",)]


def test_writes_fail_last_with_every_metric_at_100(lifecycle_db):
    db, _ = lifecycle_db
    everything_at_the_trigger(db)
    assert draft(db).status == "draft"  # requisition create
    po = one(db)
    committed = sql(db, "SELECT coalesce(sum(committed), 0) FROM project_balance")
    assert submit(db, po).status == "approval_pending"  # PO submit
    decide_po(db, po)
    run(db, po, version=str(status(db, po)[1]))  # issue: the budget commit
    assert status(db, po)[0] == "issued"
    assert sql(db, "SELECT sum(committed) FROM project_balance")[0][0] > committed[0][0]
