"""Weighted-average valuation per warehouse and item (E14-S04, AST-005..007)."""

import random
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel import migrate
from flo.kernel.errors import ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import (
    AssignmentCreate,
    DisposalCreate,
    ReceiptCreate,
    ReturnCreate,
    TransferCreate,
)
from flo.modules.assets.service import StockService
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService
from tests.assets.test_stock import call, item, rows, run
from tests.assets.test_stock_concurrency import race
from tests.assets.test_warehouses import seed
from tests.authz.conftest import load_migration
from tests.isolation.test_real_sessions import client, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import admin_id, create
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_vendors import unit


def service(db):
    return StockService(db[0], Scope(db[1]), db[3])


def receive(db, wid, bolt, quantity, cost):
    return service(db).receive(
        wid,
        ReceiptCreate(
            item_id=bolt, quantity=Decimal(quantity), unit_cost=Decimal(cost), reason="In"
        ),
    )


def dispose(db, wid, bolt, quantity):
    return service(db).dispose(
        wid, DisposalCreate(item_id=bolt, quantity=Decimal(quantity), reason="Out")
    )


def transfer(db, wid, to, bolt, quantity):
    return service(db).transfer(
        wid,
        TransferCreate(item_id=bolt, quantity=Decimal(quantity), to_warehouse_id=to, reason="Move"),
    )


def assign(db, wid, bolt, quantity):
    return service(db).assign(
        wid,
        AssignmentCreate(
            item_id=bolt, quantity=Decimal(quantity), location_note="Bay", reason="Use"
        ),
    )


def give_back(db, wid, assignment, quantity):
    return service(db).give_back(
        wid,
        ReturnCreate(assignment_id=assignment.id, quantity=Decimal(quantity), reason="Back"),
    )


def balance(db, wid, bolt):
    return rows(
        db,
        "SELECT quantity, value FROM stock_balance WHERE warehouse_id=%s AND item_id=%s",
        wid,
        bolt,
    )[0]


def reconciles(db):
    bad = rows(
        db,
        "SELECT b.warehouse_id, b.item_id, b.quantity, b.value, sum(m.value) FROM stock_balance b "
        "LEFT JOIN stock_movement m ON m.org_id=b.org_id AND m.warehouse_id=b.warehouse_id "
        "AND m.item_id=b.item_id GROUP BY b.org_id, b.warehouse_id, b.item_id "
        "HAVING b.value <> coalesce(sum(m.value),0) OR (b.quantity = 0 AND b.value <> 0)",
    )
    assert bad == []


def setup(db, *codes):
    plant = unit(db, "BU")
    return [seed(db, plant.id, code).id for code in codes], item(db, plant.id)


def test_average_over_two_receipts_then_disposal(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "10", "2")
    receive(db, w1, bolt, "10", "3")
    assert balance(db, w1, bolt) == (20, Decimal("50.0000"))
    assert service(db).stock(w1).rows[0].average_cost == Decimal("2.5000")
    gone = dispose(db, w1, bolt, "4")
    assert (gone.value, gone.value_currency) == (Decimal("-10.0000"), "USD")
    assert balance(db, w1, bolt) == (16, Decimal("40.0000"))
    reconciles(db)


def test_non_terminating_average_leaves_no_residue(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "1", "1")
    assert dispose(db, w1, bolt, "1").value == Decimal("-1.00")
    receive(db, w1, bolt, "2", "3.33")
    receive(db, w1, bolt, "1", "3.34")  # 3 units worth 10.00
    assert dispose(db, w1, bolt, "1").value == Decimal("-3.33")
    assert balance(db, w1, bolt) == (2, Decimal("6.67"))
    assert dispose(db, w1, bolt, "1").value == Decimal("-3.34")  # 3.335 rounds half up
    assert balance(db, w1, bolt) == (1, Decimal("3.33"))
    assert dispose(db, w1, bolt, "1").value == Decimal("-3.33")
    assert balance(db, w1, bolt) == (0, 0)
    reconciles(db)


def test_the_last_units_take_the_remaining_value_unrounded(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "3", "1")
    # a value finer than the currency (only reachable by hand) must still leave in full
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE stock_balance SET value=3.0050")
    assert dispose(db, w1, bolt, "3").value == Decimal("-3.0050")


def test_yen_values_are_whole_and_the_last_unit_clears(header_db):
    db = header_db
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE organization SET base_currency='JPY' WHERE org_id=%s", (db[1],))
    (w1,), bolt = setup(db, "W1")
    assert receive(db, w1, bolt, "1.5", "7").value == 11  # 10.5 rounds half up
    receive(db, w1, bolt, "1.5", "6")  # 9
    assert dispose(db, w1, bolt, "1").value == -7  # 20 / 3 = 6.67
    dispose(db, w1, bolt, "2")
    assert balance(db, w1, bolt) == (0, 0)
    reconciles(db)


def test_transfer_moves_value_at_the_source_average(header_db):
    db = header_db
    (a, b), bolt = setup(db, "A", "B")
    receive(db, a, bolt, "10", "2")
    receive(db, a, bolt, "10", "3")
    receive(db, b, bolt, "5", "4")
    pair = transfer(db, a, b, bolt, "5")
    assert (pair.out.value, pair.in_.value) == (Decimal("-12.50"), Decimal("12.50"))
    assert balance(db, b, bolt) == (10, Decimal("32.50"))
    assert service(db).stock(b).rows[0].average_cost == Decimal("3.2500")
    assert balance(db, a, bolt) == (15, Decimal("37.50"))
    reconciles(db)


def test_assignment_takes_oldest_units_at_the_average_value(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    first = receive(db, w1, bolt, "2", "1")
    receive(db, w1, bolt, "2", "3")
    out = assign(db, w1, bolt, "2")
    # FIFO: both units from the 1.00 receipt; WAC: valued at the 2.00 average, not 1.00
    assert [(o.origin_receipt_id, o.quantity) for o in service(db).lineage(w1, out.id)] == [
        (first.id, 2)
    ]
    assert (out.value, out.value_currency) == (Decimal("-4.00"), "USD")
    assert balance(db, w1, bolt) == (2, Decimal("4.00"))
    reconciles(db)


def test_returns_come_back_at_the_assigned_value_without_residue(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "2", "3.33")
    receive(db, w1, bolt, "1", "3.34")  # 3 units worth 10.00
    out = assign(db, w1, bolt, "3")
    receive(db, w1, bolt, "1", "100")  # a later average must not reprice the return
    assert give_back(db, w1, out, "1").value == Decimal("3.33")
    assert give_back(db, w1, out, "1").value == Decimal("3.33")
    assert give_back(db, w1, out, "1").value == Decimal("3.34")
    assert balance(db, w1, bolt) == (4, Decimal("110.00"))
    reconciles(db)


def test_rounded_up_shares_never_return_more_than_left(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "3", "0.01")
    receive(db, w1, bolt, "3", "0")  # 6 units worth 0.03: one unit's share rounds up to 0.01
    out = assign(db, w1, bolt, "6")
    values = [give_back(db, w1, out, "1").value for _ in range(6)]
    assert values == [Decimal("0.01")] * 3 + [Decimal(0)] * 3
    assert balance(db, w1, bolt) == (6, Decimal("0.03"))
    reconciles(db)


def test_values_reconcile_over_a_random_sequence(header_db):
    db = header_db
    (a, b), bolt = setup(db, "A", "B")
    nut = item(db, unit_of(db, a), "Nut")
    random_ = random.Random(1404)  # noqa: S311
    out = []  # (warehouse, assignment, quantity still out)
    seen = set()
    for _ in range(30):
        wid, other = random_.sample([a, b], 2)
        part = random_.choice([bolt, nut])
        held = rows(
            db,
            "SELECT quantity FROM stock_balance WHERE warehouse_id=%s AND item_id=%s",
            wid,
            part,
        )
        on_hand = held[0][0] if held else Decimal(0)
        step = random_.choice(["receive", "dispose", "transfer", "assign", "return"])
        if step == "return" and out:
            seen.add(step)
            index = random_.randrange(len(out))
            home, assignment, left = out.pop(index)
            quantity = left if random_.random() < 0.5 else (left / 3).quantize(Decimal("0.0001"))
            give_back(db, home, assignment, quantity)
            if left > quantity:
                out.append((home, assignment, left - quantity))
        elif step in ("receive", "return") or not on_hand:
            cost = Decimal(random_.randint(0, 999)) / 100
            receive(db, wid, part, str(random_.randint(1, 9)), cost)
        else:
            quantity = (
                on_hand if random_.random() < 0.25 else (on_hand / 3).quantize(Decimal("0.0001"))
            )
            if step == "assign":
                seen.add(step)
                out.append((wid, assign(db, wid, part, quantity), quantity))
            elif step == "dispose":
                dispose(db, wid, part, quantity)
            else:
                transfer(db, wid, other, part, quantity)
        reconciles(db)
    assert seen == {"assign", "return"}


def unit_of(db, wid):
    return rows(db, "SELECT unit_id FROM warehouse WHERE id=%s", wid)[0][0]


def test_two_concurrent_disposals_are_valued_on_the_locked_row(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "2", "3.33")
    receive(db, w1, bolt, "1", "3.34")

    def one(svc):
        return svc.dispose(w1, DisposalCreate(item_id=bolt, quantity=Decimal(1), reason="Scrap"))

    results = race(db, [one, one])
    assert sorted(r.value for r in results) == [Decimal("-3.34"), Decimal("-3.33")]
    assert balance(db, w1, bolt) == (1, Decimal("3.33"))
    reconciles(db)


def test_oversized_value_is_refused(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    with pytest.raises(ProblemError) as refused:
        receive(db, w1, bolt, "99999999999999", "99999999999999")
    assert refused.value.checks == {"problem": "invalid_stock"}
    receive(db, w1, bolt, "1", "90000000000000")
    with pytest.raises(ProblemError):  # the balance's sum overflows
        receive(db, w1, bolt, "1", "90000000000000")
    reconciles(db)


def test_outbound_without_a_base_currency_is_refused(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "1", "1")
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE organization SET base_currency=NULL WHERE org_id=%s", (db[1],))
    with pytest.raises(ProblemError) as refused:
        dispose(db, w1, bolt, "1")
    assert refused.value.checks == {"problem": "base_currency_unset"}


def test_stock_and_valuation_routes(header_db):
    db = header_db
    (w1, empty), bolt = setup(db, "W1", "W2")
    nut = item(db, unit_of(db, w1), "Nut")
    receive(db, w1, bolt, "3", "2")
    receive(db, w1, nut, "1", "4")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            got = await call(browser, "GET", w1, "/valuation")
            assert got.status_code == 200, got.text
            assert got.json() == {"currency": "USD", "total_value": "10.0000", "items": 2}
            assert (await call(browser, "GET", empty, "/valuation")).json() == {
                "currency": "USD",
                "total_value": "0.0000",
                "items": 0,
            }
            row = (await call(browser, "GET", w1)).json()["rows"][0]
            assert (row["value"], row["currency"], row["average_cost"]) == (
                "6.0000",
                "USD",
                "2.0000",
            )
            moves = (await call(browser, "GET", w1, "/movements")).json()["rows"]
            assert (moves[0]["value"], moves[0]["value_currency"]) == ("4.0000", "USD")

    run(scenario)


def test_migration_guard_checks_and_down_up(empty_database):  # noqa: F811
    revisions = migrate.discover_migrations(MIGRATIONS)
    mig = load_migration(MIGRATIONS / "20261203_0108_stock_value.py", "stock-value")
    migrate.apply_migrations([r for r in revisions if r.revision < "20261203_0108"], empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("value-migration"),
    ):
        tenant = create(conn)
        actor = admin_id(conn)
        scope = Scope(tenant.org_id)
        bu = OrgService(conn, scope, actor).create_unit(
            OrgUnitCreate(code="BU", name="BU", kind="bu")
        )
        w1, bolt = uuid4(), uuid4()
        with tenant_transaction(conn, scope):
            conn.execute(
                "INSERT INTO warehouse(id,org_id,unit_id,code,name,created_by)"
                " VALUES(%s,%s,%s,'W1','W1',%s)",
                (w1, tenant.org_id, bu.id, actor),
            )
            conn.execute(
                "INSERT INTO catalogue_item(id,org_id,bu_id,line_type,description,normalized,"
                "uom_code,last_unit_price,currency,last_event,last_event_at)"
                " VALUES(%s,%s,%s,'item','Bolt','bolt','EA',1,'USD','requested',now())",
                (bolt, tenant.org_id, bu.id),
            )
            conn.execute(
                "INSERT INTO stock_balance(org_id,warehouse_id,item_id,quantity)"
                " VALUES(%s,%s,%s,0)",
                (tenant.org_id, w1, bolt),
            )

        def movement(kind="receipt", quantity=5, value=1, currency="USD"):
            cost = (1, "USD") if kind == "receipt" else (None, None)
            conn.execute(
                "INSERT INTO stock_movement(id,org_id,warehouse_id,item_id,kind,quantity,"
                "unit_cost,currency,value,value_currency,reason,source_type,actor_id)"
                " VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'r','manual',%s)",
                (uuid4(), tenant.org_id, w1, bolt, kind, quantity, *cost, value, currency, actor),
            )

        mig.upgrade(conn)
        mig.downgrade(conn)
        mig.upgrade(conn)
        with tenant_transaction(conn, scope):  # the balance row survived
            assert conn.execute("SELECT quantity, value FROM stock_balance").fetchall() == [(0, 0)]
        for refused in (
            lambda: movement(value=-1),
            lambda: movement("disposal", -1, 1),
            lambda: movement(currency=None),
            lambda: conn.execute("UPDATE stock_balance SET value=1"),
            lambda: conn.execute("UPDATE stock_balance SET quantity=1, value=-1"),
        ):
            with pytest.raises(psycopg.errors.CheckViolation), tenant_transaction(conn, scope):
                refused()
        mig.downgrade(conn)
        with tenant_transaction(conn, scope):
            conn.execute(
                "INSERT INTO stock_movement(id,org_id,warehouse_id,item_id,kind,quantity,"
                "unit_cost,currency,reason,source_type,actor_id)"
                " VALUES(%s,%s,%s,%s,'receipt',1,1,'USD','r','manual',%s)",
                (uuid4(), tenant.org_id, w1, bolt, actor),
            )
        with pytest.raises(psycopg.errors.RaiseException, match="back-filled"), conn.transaction():
            mig.upgrade(conn)
