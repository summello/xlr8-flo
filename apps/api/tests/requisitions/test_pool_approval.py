"""E30-S01 P6/P7: a standalone approval draws on the organization pool."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from threading import Barrier
from time import sleep
from uuid import uuid4

import psycopg
import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.approvals import decisions
from flo.modules.approvals.schemas import DecisionWrite
from flo.modules.approvals.service import decide, instances_for
from flo.modules.budget.schemas import AdjustmentCreate, AllocationCreate, PoolFundingCreate
from flo.modules.budget.service import allocate, fund_pool, request_change
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService, today
from tests.approvals.test_project_wiring import publish
from tests.requisitions.test_approval_concurrency import prepare
from tests.requisitions.test_approval_effects import (
    approve,
    drift,
    grant,
    reviewer,
    standalone,
    state,
)
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import connection_url, project, unit
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db

COUNTS = (
    "SELECT (SELECT count(*) FROM project),(SELECT count(*) FROM ledger_entry),"
    "(SELECT count(*) FROM org_pool_entry),(SELECT count(*) FROM approval_decision)"
)


def enforce(db, amount):
    OrgService(db[0], Scope(db[1]), db[3]).set_setting(
        "budget.pool_enforced", SettingPut(value=True)
    )
    fund_pool(
        db[0],
        Scope(db[1]),
        PoolFundingCreate.model_validate(
            dict(amount=amount, currency="USD", effective_date=today(), reason="Pool for tests")
        ),
        db[3],
        uuid4().hex,
    )


def available(db):
    return sql(db, "SELECT available FROM org_pool_balance")[0][0]


def test_insufficient_pool_leaves_the_task_open(lifecycle_db):
    db, _ = lifecycle_db
    grant(db, "budget.allocate")
    row = standalone(db)  # 60
    enforce(db, "59.99")
    before = sql(db, COUNTS)
    with pytest.raises(ProblemError) as error:
        approve(db, row)
    assert error.value.code == ErrorCode.INSUFFICIENT_BUDGET
    assert error.value.checks["problem"] == "organization_pool_insufficient"
    after = state(db, row.id)
    assert after.status == "approval_pending" and after.approval.status == "running"
    assert sql(db, COUNTS) == before
    assert available(db) == Decimal("59.99")
    assert drift(db) == []


def test_standalone_approval_draws(lifecycle_db):
    db, _ = lifecycle_db
    grant(db, "budget.allocate")
    row = standalone(db)
    enforce(db, "100")
    approve(db, row)
    assert state(db, row.id).status == "sourcing_in_progress"
    assert available(db) == Decimal(40)
    assert sql(db, "SELECT kind,amount FROM org_pool_entry WHERE kind<>'funding'") == [
        ("draw", Decimal(60))
    ]


@contextmanager
def connection(db):
    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
        correlation_context("pool-approval-race"),
    ):
        conn.execute("SET lock_timeout = '10s'")
        yield conn


def draw(db, conn, target):
    allocate(
        conn,
        Scope(db[1]),
        target.id,
        AllocationCreate.model_validate(
            dict(amount="30", currency="USD", effective_date=today(), reason="Direct allocation")
        ),
        db[3],
        uuid4().hex,
    )


def approval(db, conn, prepared):
    task, version, actor = prepared
    decide(
        conn,
        Scope(db[1]),
        task_id=task,
        actor_id=actor,
        body=DecisionWrite(outcome="approve", document_version=version),
    )


@pytest.mark.parametrize("first", ["draw", "approval"])
def test_a_draw_and_a_standalone_approval_do_not_deadlock(lifecycle_db, first):
    db, _ = lifecycle_db
    grant(db, "budget.allocate")
    target = project(db, unit(db, uuid4().hex))
    sql(db, "UPDATE project SET status='active' WHERE id=%s RETURNING 1", (target.id,))
    prepared = prepare(db, standalone(db))
    enforce(db, "100")
    with connection(db) as holder, connection(db) as waiter:

        def in_context(step):
            def run(conn):
                with correlation_context("pool-approval-step"):  # threads do not inherit it
                    step(conn)

            return run

        steps = {
            "draw": in_context(lambda conn: draw(db, conn, target)),
            "approval": in_context(lambda conn: approval(db, conn, prepared)),
        }
        second = next(name for name in steps if name != first)
        with ThreadPoolExecutor(1) as threads:
            with holder.transaction():
                steps[first](holder)  # holds every lock it took until this block ends
                blocked = threads.submit(steps[second], waiter)
                for _ in range(500):
                    waiting = (
                        db[0]
                        .execute(
                            "SELECT 1 FROM pg_stat_activity "
                            "WHERE pid=%s AND wait_event_type='Lock'",
                            (waiter.info.backend_pid,),
                        )
                        .fetchone()
                    )
                    if waiting or blocked.done():
                        break
                    sleep(0.01)
                assert waiting, blocked.exception() if blocked.done() else "never blocked"
            blocked.result(timeout=20)
    assert available(db) == Decimal(10)
    assert drift(db) == []


def adjustment(db, target):
    """A budget adjustment of 10 waiting for its approver."""
    request = request_change(
        db[0],
        Scope(db[1]),
        target.id,
        AdjustmentCreate.model_validate(
            dict(amount="10", currency="USD", effective_date=today(), reason="More budget")
        ),
        db[3],
        uuid4().hex,
    )
    [task] = instances_for(db[0], Scope(db[1]), "budget_change", request.id)[-1].tasks
    return task.id, 1, reviewer(db)


@pytest.mark.parametrize("enforced", [False, True])
@pytest.mark.parametrize(
    "kinds", [("adjustment",) * 2, ("adjustment", "standalone"), ("standalone",) * 2]
)
def test_two_approvals_that_post_budget_do_not_deadlock(lifecycle_db, monkeypatch, kinds, enforced):
    db, _ = lifecycle_db
    grant(db, "budget.allocate")
    grant(db, "budget.approve")
    publish((db, None, None), "budget_change")
    if enforced:
        enforce(db, "200")
    prepared = []
    for kind in kinds:
        if kind == "standalone":
            prepared.append(prepare(db, standalone(db)))
        else:
            target = project(db, unit(db, uuid4().hex))
            sql(db, "UPDATE project SET status='active' WHERE id=%s RETURNING 1", (target.id,))
            prepared.append(adjustment(db, target))
    insert, both_decided = decisions._insert, Barrier(2)

    def held(*args, **kwargs):
        id = insert(*args, **kwargs)  # its foreign key share-locks the organization row
        both_decided.wait(timeout=20)
        return id

    monkeypatch.setattr(decisions, "_insert", held)

    def run(one):
        with connection(db) as conn:
            approval(db, conn, one)

    with ThreadPoolExecutor(2) as threads:
        list(threads.map(run, prepared))
    if enforced:
        spent = sum(60 if kind == "standalone" else 10 for kind in kinds)
        assert available(db) == 200 - spent
    assert drift(db) == []
