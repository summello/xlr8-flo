"""E15-S12 (D-44): a project whose balance is non-zero cannot be deleted. Real Postgres."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.schemas import AdjustmentCreate, AllocationCreate
from flo.modules.budget.service import adjust, allocate
from flo.modules.projects.service import ProjectService
from tests.approvals.test_workflow_definitions import workflow_db as workflow_db
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import project, unit
from tests.requisitions.test_soft_delete import audit_actions, status_of


def set_buckets(db, project_id, allocated=0, reserved=0, committed=0, actual=0):
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute(
            "UPDATE project_balance SET allocated=%s,reserved=%s,committed=%s,actual=%s "
            "WHERE project_id=%s",
            (allocated, reserved, committed, actual, project_id),
        )


def posting(amount, reason):
    return {"amount": amount, "currency": "USD", "effective_date": date.today(), "reason": reason}


def delete(db, project_id, conn=None):
    ProjectService(conn or db[0], Scope(db[1]), db[3]).delete(project_id)


def fund(db, project_id, conn=None):
    allocate(
        conn or db[0],
        Scope(db[1]),
        project_id,
        AllocationCreate.model_validate(posting("100", "Fund the draft project")),
        db[3],
        uuid4().hex,
    )


def assert_refused(db, project_id):
    with pytest.raises(ProblemError) as error:
        delete(db, project_id)
    assert error.value.code == ErrorCode.CONFLICT
    assert error.value.checks == {"problem": "balance_not_zero"}
    assert status_of(db, "project", project_id) == "draft"
    assert "project.delete" not in audit_actions(db, project_id)


@pytest.mark.parametrize(
    "buckets",
    [
        {"allocated": 100},
        {"allocated": 40, "reserved": 40},  # available is 0, the budget is still held
        {"reserved": 1},
        {"committed": 1},
        {"actual": 1},
    ],
)
def test_a_non_zero_bucket_refuses_deletion(header_db, buckets):
    p = project(header_db, unit(header_db))
    fund(header_db, p.id)
    set_buckets(header_db, p.id, **buckets)
    assert_refused(header_db, p.id)


def test_unfunded_and_funded_to_zero_drafts_delete(header_db):
    db = header_db
    bu = unit(db)
    unfunded, zeroed, released = project(db, bu), project(db, bu), project(db, bu)
    db[0].execute("DELETE FROM project_balance WHERE project_id=%s", (unfunded.id,))
    fund(db, zeroed.id)
    set_buckets(db, zeroed.id)
    fund(db, released.id)
    allocate_back(db, released.id)
    for row in (unfunded, zeroed, released):
        delete(db, row.id)
        assert status_of(db, "project", row.id) == "deleted"
        assert audit_actions(db, row.id)[-1] == "project.delete"


def allocate_back(db, project_id):
    adjust(
        db[0],
        Scope(db[1]),
        project_id,
        AdjustmentCreate.model_validate(posting("-100", "Give the budget back")),
        db[3],
        uuid4().hex,
    )


def test_a_non_draft_answers_not_draft_before_the_balance(header_db):
    p = project(header_db, unit(header_db))
    fund(header_db, p.id)
    header_db[0].execute("UPDATE project SET status='active' WHERE id=%s", (p.id,))
    with pytest.raises(ProblemError) as error:
        delete(header_db, p.id)
    assert error.value.checks == {"problem": "not_draft"}


def test_route_refusal_carries_no_figures_and_is_re_evaluated_on_retry(header_db):
    db = header_db
    p = project(db, unit(db))
    fund(db, p.id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = f"/api/v1/projects/{p.id}"
            sent = headers(browser, "k-funded")
            refused = await browser.request("DELETE", path, headers=sent)
            assert refused.status_code == 409, refused.text
            body = refused.json()
            assert body["checks"] == {"problem": "balance_not_zero"}
            shown = str({k: v for k, v in body.items() if k not in {"correlation_id", "instance"}})
            assert "100" not in shown and "0.00" not in shown
            allocate_back(db, p.id)
            assert (await browser.request("DELETE", path, headers=sent)).status_code == 204
            assert (await browser.request("DELETE", path, headers=sent)).status_code == 204

    asyncio.run(scenario())
    assert audit_actions(db, p.id).count("project.delete") == 1


def blocked_backends(db):
    return (
        db[0]
        .execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
            "AND wait_event_type='Lock'"
        )
        .fetchone()[0]
    )


@pytest.mark.parametrize("has_row", [True, False], ids=["funded-to-zero", "never-funded"])
def test_an_uncommitted_allocation_racing_a_delete_refuses_the_delete(header_db, has_row):
    """The allocation holds its locks, the delete queues behind it, then sees the new money."""
    db = header_db
    p = project(db, unit(db))
    if has_row:
        fund(db, p.id)
        allocate_back(db, p.id)
    else:
        db[0].execute("DELETE FROM project_balance WHERE project_id=%s", (p.id,))

    def attempt():
        with psycopg.connect(connection_url(db[0]), autocommit=True) as conn:
            with correlation_context("delete-race"):
                conn.execute("SET lock_timeout='10s'")
                try:
                    delete(db, p.id, conn)
                    return "deleted"
                except ProblemError as error:
                    return error.checks["problem"]

    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as funder,
        ThreadPoolExecutor(1) as pool,
    ):
        with tenant_transaction(funder, Scope(db[1])):
            fund(db, p.id, funder)
            result = pool.submit(attempt)
            deadline = time.monotonic() + 10
            while not blocked_backends(db) and not result.done():
                assert time.monotonic() < deadline
                time.sleep(0.02)
        assert result.result(15) == "balance_not_zero"
    assert status_of(db, "project", p.id) == "draft"


def test_a_delete_that_wins_refuses_the_waiting_allocation(header_db):
    db = header_db
    p = project(db, unit(db))
    fund(db, p.id)
    allocate_back(db, p.id)

    def attempt():
        with psycopg.connect(connection_url(db[0]), autocommit=True) as conn:
            with correlation_context("delete-race"):
                conn.execute("SET lock_timeout='10s'")
                try:
                    fund(db, p.id, conn)
                    return "funded"
                except ProblemError as error:
                    return error.code

    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as deleter,
        ThreadPoolExecutor(1) as pool,
    ):
        with tenant_transaction(deleter, Scope(db[1])):
            delete(db, p.id, deleter)
            result = pool.submit(attempt)
            deadline = time.monotonic() + 10
            while not blocked_backends(db) and not result.done():
                assert time.monotonic() < deadline
                time.sleep(0.02)
        assert result.result(15) != "funded"
    assert status_of(db, "project", p.id) == "deleted"
    balance = (
        db[0]
        .execute("SELECT allocated FROM project_balance WHERE project_id=%s", (p.id,))
        .fetchone()
    )
    assert balance == (Decimal(0),)
