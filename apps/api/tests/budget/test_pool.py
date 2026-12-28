"""E30-S01 (BUD-007): allocations and adjustments draw on the organization budget pool."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psycopg
import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget import pool as pool_module
from flo.modules.budget import reconcile
from flo.modules.budget.schemas import (
    AdjustmentCreate,
    AllocationCreate,
    PoolFundingCreate,
    TransferCreate,
)
from flo.modules.budget.service import (
    adjust,
    allocate,
    fund_pool,
    read_pool,
    reverse_entry,
    transfer,
)
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.identity.service import BASELINE_ROLE_PERMISSIONS
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService
from tests.authz.conftest import ROOT, load_migration
from tests.authz.conftest import authorization_database as authorization_database
from tests.authz.test_effective_access import grant_permissions
from tests.authz.test_resolver import insert_identity, service_for
from tests.budget.test_allocation import allocation_db as allocation_db
from tests.budget.test_allocation import app, project
from tests.budget.test_concurrency import connect
from tests.budget.test_post_entry import posting_db as posting_db
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database
from tests.projects.conftest import body, service, unit
from tests.projects.conftest import project_db as project_db

[_POOL_PATH] = (ROOT / "migrations").glob("*_org_budget_pool.py")
POOL = load_migration(_POOL_PATH, "pool_migration")
RECONCILE = load_migration(ROOT / "migrations/20261008_0026_budget_reconcile.py", "pool_recon")
TODAY = date(2026, 8, 26)
REASON = "Authorized manual funding"


@pytest.fixture
def pool_db(allocation_db):
    db = allocation_db
    POOL.upgrade(db.connection)
    grant_permissions(db, db.actor_id, "budget.view")
    try:
        yield db
    finally:
        db.connection.execute("RESET ROLE")
        POOL.downgrade(db.connection)


def setting(db, value, key="budget.pool_enforced"):
    svc = OrgService(db.connection, Scope(db.org_a), db.actor_id)
    svc.set_setting(key, SettingPut(value=value))


def money(amount, currency="USD", **changes):
    return dict(amount=amount, currency=currency, effective_date=TODAY, reason=REASON) | changes


def funding(amount, currency="USD", **changes):
    return PoolFundingCreate.model_validate(money(amount, currency, **changes))


def fund(db, amount, currency="USD", key=None, conn=None, **changes):
    return fund_pool(
        conn or db.connection,
        Scope(db.org_a),
        funding(amount, currency, **changes),
        db.actor_id,
        key or uuid4().hex,
    )


def give(db, row, amount, key=None, conn=None):
    return allocate(
        conn or db.connection,
        Scope(db.org_a),
        row.id,
        AllocationCreate.model_validate(money(amount)),
        db.actor_id,
        key or uuid4().hex,
    )


def change(db, row, amount):
    return adjust(
        db.connection,
        Scope(db.org_a),
        row.id,
        AdjustmentCreate.model_validate(money(amount)),
        db.actor_id,
        uuid4().hex,
    )


def one(db, query):
    return db.connection.execute(query).fetchone()


def pool(db, currency="USD"):
    """The balance row, after checking it against the sum of its entries."""
    row = one(
        db,
        "SELECT funded,drawn,available FROM org_pool_balance "
        f"WHERE org_id='{db.org_a}' AND currency='{currency}'",
    )
    total = one(
        db,
        "SELECT COALESCE(sum(amount) FILTER (WHERE kind='funding'),0),"
        "COALESCE(sum(amount) FILTER (WHERE kind='draw'),0)"
        "-COALESCE(sum(amount) FILTER (WHERE kind='return'),0) FROM org_pool_entry "
        f"WHERE org_id='{db.org_a}' AND currency='{currency}'",
    )
    assert row is not None and row[:2] == total
    return row[2]


def refused(call, problem):
    with pytest.raises(ProblemError) as error:
        call()
    assert error.value.checks["problem"] == problem, error.value.detail
    return error.value


COUNTS = "SELECT (SELECT count(*) FROM ledger_entry),(SELECT count(*) FROM org_pool_entry)"


def test_flag_off_writes_no_pool_row_and_refuses_funding(pool_db):
    db = pool_db
    row = project(db)
    give(db, row, "100")
    change(db, row, "-10")
    refused(lambda: fund(db, "5"), "pool_not_enforced")
    assert one(db, "SELECT count(*) FROM org_pool_balance") == (0,)
    assert one(db, "SELECT count(*) FROM org_pool_entry") == (0,)


def test_turning_it_on_changes_no_money_row_and_off_is_refused_once_used(pool_db):
    db = pool_db
    give(db, project(db), "100")
    money_rows = (
        "SELECT (SELECT jsonb_agg(e ORDER BY id) FROM ledger_entry e),"
        "(SELECT jsonb_agg(b ORDER BY project_id) FROM project_balance b)"
    )
    before = one(db, money_rows)
    setting(db, True)
    assert one(db, money_rows) == before
    assert one(db, "SELECT count(*) FROM org_pool_entry") == (0,)
    setting(db, False)  # nothing entered yet
    setting(db, True)
    fund(db, "5")
    error = refused(lambda: setting(db, False), "pool_in_use")
    assert error.code == ErrorCode.CONFLICT
    refused(
        lambda: OrgService(db.connection, Scope(db.org_a), db.actor_id).clear_setting(
            "budget.pool_enforced", None
        ),
        "pool_in_use",
    )


def test_funding_draw_return_and_reversal_keep_the_balance(pool_db):
    db = pool_db
    setting(db, True)
    row = project(db)
    fund(db, "100")
    assert pool(db) == 100
    allocation = give(db, row, "60")
    assert pool(db) == 40
    change(db, row, "-20")
    assert pool(db) == 60
    extra = change(db, row, "10")
    assert pool(db) == 50
    fund(db, "-50")
    assert pool(db) == 0

    reverse(db, extra, "undo-extra")
    assert pool(db) == 10
    reverse(db, extra, "undo-extra")  # replay moves nothing
    assert pool(db) == 10
    assert allocation.entries[0].id in [e.ledger_entry_id for e in read_pool_of(db).entries]
    for statement in (
        "UPDATE org_pool_entry SET amount=1",
        "DELETE FROM org_pool_entry",
        "TRUNCATE org_pool_entry",
    ):
        with pytest.raises(Exception, match="append.only"):
            with db.connection.transaction():
                db.connection.execute(statement)


def reverse(db, posted, key):
    return reverse_entry(
        db.connection,
        Scope(db.org_a),
        entry_id=posted.entries[0].id,
        actor_id=db.actor_id,
        effective_date=TODAY,
        reason=REASON,
        idempotency_key=key,
    )


def test_reversing_budget_from_before_the_pool_leaves_the_pool_alone(pool_db):
    db = pool_db
    row = project(db)
    allocation, cut = give(db, row, "100"), change(db, row, "-30")
    setting(db, True)
    fund(db, "5")
    reverse(db, cut, "undo-cut")  # +30, more than the pool holds
    reverse(db, allocation, "undo-allocation")  # -100, not money the pool gave
    assert pool(db) == 5
    assert one(db, "SELECT count(*) FROM org_pool_entry") == (1,)


@pytest.mark.parametrize("enforced", [False, True])
def test_the_setting_cannot_change_after_a_posting_has_read_it(pool_db, monkeypatch, enforced):
    db = pool_db
    row = project(db)
    setting(db, enforced)
    if enforced:
        fund(db, "10")
    read_setting, probed = pool_module._org_setting, []

    def probe(repo, key):
        value = read_setting(repo, key)
        with connect(db) as other, tenant_transaction(other, Scope(db.org_a)):
            with pytest.raises(psycopg.errors.LockNotAvailable), other.transaction():
                other.execute("SELECT id FROM organization FOR UPDATE NOWAIT")  # as a change does
        probed.append(value)
        return value

    monkeypatch.setattr(pool_module, "_org_setting", probe)
    change(db, row, "10")
    assert probed == [enforced]


def read_pool_of(db):
    return read_pool(db.connection, Scope(db.org_a))


def test_cutting_budget_from_before_the_pool_returns_it_to_the_pool(pool_db):
    db = pool_db
    row = project(db)
    give(db, row, "100")
    setting(db, True)
    change(db, row, "-40")
    assert pool(db) == 40


def test_reversing_a_negative_adjustment_draws_and_can_be_refused(pool_db):
    db = pool_db
    setting(db, True)
    row = project(db)
    fund(db, "100")
    give(db, row, "100")
    back = change(db, row, "-40")
    fund(db, "-40")
    before = one(db, COUNTS)
    refused(lambda: reverse(db, back, "undo"), "organization_pool_insufficient")
    assert one(db, COUNTS) == before and pool(db) == 0


@pytest.mark.parametrize("allow_negative", [False, True])
def test_insufficient_pool_writes_nothing(pool_db, allow_negative):
    db = pool_db
    setting(db, True)
    setting(db, allow_negative, "allow_negative_budget")
    row = project(db)
    fund(db, "10")
    fund(db, "500", "EUR")  # another currency never covers a USD draw
    before = one(db, COUNTS)
    for call in (lambda: give(db, row, "10.01"), lambda: change(db, row, "11")):
        error = refused(call, "organization_pool_insufficient")
        assert error.code == ErrorCode.INSUFFICIENT_BUDGET
        assert error.checks["available"] == "10.0000" and error.checks["currency"] == "USD"
    refused(lambda: fund(db, "-10.01"), "organization_pool_insufficient")
    assert one(db, COUNTS) == before
    assert pool(db) == 10 and pool(db, "EUR") == 500
    assert one(db, "SELECT allocated FROM project_balance") == (Decimal(0),)


def test_budget_a_project_never_had_cannot_become_pool_money(pool_db):
    """Negative budgets are allowed, and still nothing takes a project's budget below zero: not a
    cut, not a transfer to a project that would return it, not undoing an allocation it passed on.
    Plant: drop the check in `post_entry`."""
    db = pool_db
    setting(db, True)
    setting(db, True, "allow_negative_budget")
    row = project(db)
    other = service(db).create(body(SimpleNamespace(id=row.bu_id)))
    db.connection.execute("UPDATE project SET status='active' WHERE id=%s", (other.id,))
    fund(db, "100")

    def pass_on(amount):
        move = TransferCreate.model_validate(
            money(amount, from_project_id=row.id, to_project_id=other.id)
        )
        return transfer(db.connection, Scope(db.org_a), move, db.actor_id, uuid4().hex)

    refused(lambda: change(db, row, "-100"), "project_budget_below_zero")
    refused(lambda: pass_on("100"), "project_budget_below_zero")
    posted = give(db, row, "100")
    pass_on("60")
    refused(lambda: reverse(db, posted, "undo"), "project_budget_below_zero")
    assert pool(db) == 0
    change(db, row, "-40")  # what it still has goes back
    assert pool(db) == 40


def test_parent_funding_and_transfers_leave_the_pool_alone(pool_db):
    db = pool_db
    setting(db, True)
    bu = unit(db)
    svc = service(db)
    parent = svc.create(body(bu))
    db.connection.execute("UPDATE project SET status='active' WHERE id=%s", (parent.id,))
    fund(db, "100")
    give(db, parent, "100")
    children = []
    for _ in range(2):
        child = svc.create(body(bu, parent_id=parent.id))
        db.connection.execute("UPDATE project SET status='active' WHERE id=%s", (child.id,))
        children.append(child)
    before = one(db, "SELECT count(*) FROM org_pool_entry")
    allocate(
        db.connection,
        Scope(db.org_a),
        children[0].id,
        AllocationCreate.model_validate(money("30")),
        db.actor_id,
        "roll-down",
        permitted_at=lambda _: True,
    )
    transfer(
        db.connection,
        Scope(db.org_a),
        TransferCreate.model_validate(
            money("10", from_project_id=children[0].id, to_project_id=children[1].id)
        ),
        db.actor_id,
        "move",
    )
    assert one(db, "SELECT count(*) FROM org_pool_entry") == before
    assert pool(db) == 0


def test_evidence_is_required_when_the_organization_asks(pool_db):
    db = pool_db
    setting(db, True)
    setting(db, True, "budget.evidence_required")
    with pytest.raises(ProblemError) as error:
        fund(db, "5")
    assert error.value.errors[0].field == "evidence_ref"
    assert fund(db, "5", evidence_ref="board-minute-7").evidence_ref == "board-minute-7"


def test_replayed_keys_move_the_pool_once(pool_db):
    db = pool_db
    setting(db, True)
    row = project(db)
    first = fund(db, "100", key="seed")
    assert fund(db, "100", key="seed") == first
    error = refused(lambda: fund(db, "101", key="seed"), "idempotency_conflict")
    assert error.code == ErrorCode.IDEMPOTENCY_KEY_REUSED
    give(db, row, "60", key="draw")
    give(db, row, "60", key="draw")
    assert pool(db) == 40
    assert one(db, "SELECT count(*) FROM org_pool_entry") == (2,)


def test_two_allocations_against_a_pool_that_covers_one(pool_db):
    db = pool_db
    setting(db, True)
    bu = unit(db)
    first, second = service(db).create(body(bu)), service(db).create(body(bu))
    db.connection.execute("UPDATE project SET status='active'")
    for _ in range(5):
        fund(db, "100")
        barrier = Barrier(2)

        def attempt(row):
            with connect(db) as conn, correlation_context("pool-race"):
                barrier.wait(timeout=10)
                try:
                    give(db, row, "60", conn=conn)
                    conn.commit()
                    return "success"
                except ProblemError as exc:
                    conn.rollback()
                    return exc.checks.get("problem") if exc.checks else exc.detail

        with ThreadPoolExecutor(2) as threads:
            results = sorted(threads.map(attempt, [first, second]))
        assert results == ["organization_pool_insufficient", "success"]
        assert pool(db) == 40
        fund(db, "-40")


def test_the_pool_row_is_locked_before_it_is_read_and_before_the_project(pool_db):
    db = pool_db
    setting(db, True)
    row = project(db)
    fund(db, "10")
    give(db, row, "10")  # the pool is now empty and the project balance row exists
    with connect(db) as holder:
        with tenant_transaction(holder, Scope(db.org_a)):
            holder.execute("SELECT * FROM org_pool_balance FOR UPDATE")
            with connect(db) as waiter, correlation_context("pool-lock"):
                waiter.execute("SET statement_timeout = '1500ms'")
                with ThreadPoolExecutor(1) as threads:
                    blocked = threads.submit(give, db, row, "5", None, waiter)
                    with connect(db) as probe:
                        for _ in range(100):
                            waiting = probe.execute(
                                "SELECT 1 FROM pg_stat_activity WHERE pid=%s "
                                "AND wait_event_type='Lock'",
                                (waiter.info.backend_pid,),
                            ).fetchone()
                            probe.rollback()
                            if waiting:
                                break
                            blocked_done = blocked.done()
                            assert not blocked_done, "read the pool without waiting for its lock"
                            probe.execute("SELECT pg_sleep(0.01)")
                        assert waiting
                        # Waiting for the pool, it holds no project balance yet.
                        with tenant_transaction(probe, Scope(db.org_a)):
                            probe.execute("SELECT * FROM project_balance FOR UPDATE NOWAIT")
                    with pytest.raises(psycopg.errors.QueryCanceled):
                        blocked.result(timeout=10)
                waiter.rollback()


def send(db, method, viewer=None, key=None, data=None):
    async def call():
        transport = httpx.ASGITransport(app=app(db, viewer))
        async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
            if method == "GET":
                return await client.get("/api/v1/budget/pool")
            return await client.post(
                "/api/v1/budget/pool/funding",
                json=data or money("25", effective_date=TODAY.isoformat()),
                headers={"Idempotency-Key": key or uuid4().hex},
            )

    return asyncio.run(call())


def holder_of(db, role_code=None, *permissions, target=None):
    user = insert_identity(db, f"pool-{uuid4().hex[:8]}")
    with service_for(db, Scope(db.org_a), f"pool-grant-{uuid4().hex}") as identity:
        if role_code is None:
            role = identity.create_role(f"r-{uuid4().hex[:8]}", f"Pool {uuid4().hex[:8]}")
            for permission in permissions:
                identity.grant_permission(role.id, permission)
        else:
            role = next(
                r for code, r in identity.seed_baseline_roles().items() if str(code) == role_code
            )
        identity.grant_role(user, role.id, target or AuthorizationTarget.organization(db.org_a))
    return user


def test_routes_fund_read_and_replay(pool_db):
    db = pool_db
    setting(db, True)
    first = send(db, "POST", key="http-seed")
    assert first.status_code == 201, first.text
    assert send(db, "POST", key="http-seed").json() == first.json()
    page = send(db, "GET").json()
    assert page["balances"] == [
        {"currency": "USD", "funded": "25.0000", "drawn": "0.0000", "available": "25.0000"}
    ]
    assert [e["amount"] for e in page["entries"]] == ["25.0000"]
    assert one(db, "SELECT count(*) FROM audit_log WHERE action='budget.pool.fund'") == (1,)


@pytest.mark.parametrize("role_code", sorted(str(code) for code in BASELINE_ROLE_PERMISSIONS))
def test_pool_routes_per_baseline_role(pool_db, role_code):
    db = pool_db
    setting(db, True)
    granted = next(p for code, p in BASELINE_ROLE_PERMISSIONS.items() if str(code) == role_code)
    user = holder_of(db, role_code)
    assert send(db, "GET", user).status_code == (200 if "budget.view" in granted else 403)
    assert send(db, "POST", user).status_code == (201 if "budget.allocate" in granted else 403)


def test_a_unit_scoped_holder_cannot_touch_the_pool(pool_db):
    db = pool_db
    setting(db, True)
    bu = unit(db).id
    user = holder_of(
        db,
        None,
        "budget.allocate",
        "budget.view",
        target=AuthorizationTarget(ScopeType.BU, bu),
    )
    assert send(db, "POST", user).status_code == 403
    assert send(db, "GET", user).status_code == 403
    assert one(db, "SELECT count(*) FROM org_pool_entry") == (0,)


def test_pool_is_invisible_to_another_tenant(pool_db):
    db = pool_db
    setting(db, True)
    fund(db, "100", key="shared-key")
    other = read_pool(db.connection, Scope(db.org_b))
    assert other.balances == [] and other.entries == []
    # The other organization cannot spend or replay this one's money.
    with pytest.raises(ProblemError) as error:
        fund_pool(db.connection, Scope(db.org_b), funding("-1"), db.actor_id, "shared-key")
    assert error.value.checks["problem"] == "pool_not_enforced"
    assert pool(db) == 100


def test_reconcile_reports_planted_pool_drift(pool_db):
    db = pool_db
    RECONCILE.upgrade(db.connection)
    try:
        setting(db, True)
        fund(db, "100")
        run = "SELECT status,drift_rows FROM reconcile_run WHERE id='{}'"
        clean = reconcile.reconcile_org(db.connection, Scope(db.org_a))
        assert one(db, run.format(clean)) == ("ok", 0)
        db.connection.execute("UPDATE org_pool_balance SET funded=funded+7")
        drifted = reconcile.reconcile_org(db.connection, Scope(db.org_a))
        assert one(db, run.format(drifted)) == ("drift", 1)
        assert one(db, "SELECT funded FROM org_pool_balance") == (Decimal(107),)
    finally:
        RECONCILE.downgrade(db.connection)


def test_migration_up_and_down_keeps_money_rows(pool_db):
    db = pool_db
    give(db, project(db), "100")
    before = one(db, "SELECT jsonb_agg(e ORDER BY id) FROM ledger_entry e")
    POOL.downgrade(db.connection)
    assert one(db, "SELECT to_regclass('org_pool_entry'),to_regclass('org_pool_balance')") == (
        None,
        None,
    )
    POOL.upgrade(db.connection)
    assert one(db, "SELECT jsonb_agg(e ORDER BY id) FROM ledger_entry e") == before
    for table in ("org_pool_balance", "org_pool_entry"):
        assert one(
            db,
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class "
            f"WHERE oid='{table}'::regclass",
        ) == (True, True)
