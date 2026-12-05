"""Stock guards against real concurrent connections (two sessions, real Postgres)."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import psycopg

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
from tests.assets.test_stock import item, on_hand
from tests.assets.test_warehouses import seed
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_vendors import unit


def stock(db, bolt, wid, quantity):
    StockService(db[0], Scope(db[1]), db[3]).receive(
        wid,
        ReceiptCreate(item_id=bolt, quantity=Decimal(quantity), unit_cost=Decimal(1), reason="In"),
    )


def race(db, jobs):
    barrier = Barrier(len(jobs))

    def go(i):
        with (
            psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
            correlation_context(f"stock-{i}"),
        ):
            service = StockService(conn, Scope(db[1]), db[3])
            barrier.wait()
            try:
                return jobs[i](service)
            except ProblemError as exc:
                return exc

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(go, range(len(jobs))))


def test_two_concurrent_disposals_of_three_against_five_exactly_one_wins(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    stock(db, bolt, w1.id, "5")

    def dispose(service):
        return service.dispose(
            w1.id, DisposalCreate(item_id=bolt, quantity=Decimal(3), reason="Scrap")
        )

    results = race(db, [dispose, dispose])
    refused = [r for r in results if isinstance(r, ProblemError)]
    assert len(refused) == 1 and refused[0].checks == {"problem": "insufficient_stock"}
    assert on_hand(db, w1.id, bolt) == 2


def test_opposite_transfers_complete_without_deadlock(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1, w2 = seed(db, plant.id, "W1"), seed(db, plant.id, "W2")
    bolt = item(db, plant.id)
    stock(db, bolt, w1.id, "5")
    stock(db, bolt, w2.id, "5")

    def move(src, dst):
        return lambda service: service.transfer(
            src,
            TransferCreate(item_id=bolt, quantity=Decimal(2), to_warehouse_id=dst, reason="Swap"),
        )

    for _ in range(5):
        results = race(db, [move(w1.id, w2.id), move(w2.id, w1.id)])
        assert not any(isinstance(r, BaseException) for r in results), results
    assert on_hand(db, w1.id, bolt) + on_hand(db, w2.id, bolt) == 10
    with tenant_transaction(db[0], Scope(db[1])):
        total = db[0].execute("SELECT sum(quantity) FROM stock_movement").fetchone()[0]
    assert total == 10


def test_two_concurrent_assignments_of_six_against_ten_exactly_one_wins(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    stock(db, bolt, w1.id, "5")
    stock(db, bolt, w1.id, "5")

    def give(service):
        return service.assign(
            w1.id,
            AssignmentCreate(
                item_id=bolt, quantity=Decimal(6), reason="Issue", location_note="Site"
            ),
        )

    results = race(db, [give, give])
    refused = [r for r in results if isinstance(r, ProblemError)]
    assert len(refused) == 1 and refused[0].checks == {"problem": "insufficient_stock"}
    won = next(r for r in results if not isinstance(r, ProblemError))
    with tenant_transaction(db[0], Scope(db[1])):
        layers = (
            db[0]
            .execute(
                "SELECT origin_receipt_id, quantity_remaining FROM stock_layer ORDER BY received_at"
            )
            .fetchall()
        )
    assert [(o.origin_receipt_id, o.quantity) for o in won.origins] == [
        (layers[0][0], 5),
        (layers[1][0], 1),
    ]
    assert [q for _, q in layers] == [0, 4]


def test_two_concurrent_returns_of_three_against_four_out_exactly_one_wins(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    stock(db, bolt, w1.id, "4")
    out = StockService(db[0], Scope(db[1]), db[3]).assign(
        w1.id,
        AssignmentCreate(item_id=bolt, quantity=Decimal(4), reason="Issue", location_note="Site"),
    )

    def back(service):
        return service.give_back(
            w1.id, ReturnCreate(assignment_id=out.id, quantity=Decimal(3), reason="Back")
        )

    results = race(db, [back, back])
    refused = [r for r in results if isinstance(r, ProblemError)]
    assert len(refused) == 1 and refused[0].checks == {"problem": "return_exceeds_assignment"}
    assert on_hand(db, w1.id, bolt) == 3


def test_the_balance_is_locked_before_any_layer(header_db):
    """While a peer holds the balance, a waiting assignment must hold no layer lock."""
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    stock(db, bolt, w1.id, "10")
    url = connection_url(db[0])

    def blocked_assignment():
        with psycopg.connect(url, autocommit=True) as conn, correlation_context("stock-order"):
            return StockService(conn, Scope(db[1]), db[3]).assign(
                w1.id,
                AssignmentCreate(
                    item_id=bolt, quantity=Decimal(1), reason="x", location_note="Roof"
                ),
            )

    with ThreadPoolExecutor(max_workers=1) as pool, psycopg.connect(url) as holder:
        holder.execute("SELECT set_config('app.org_id', %s, true)", (str(db[1]),))
        holder.execute("SELECT 1 FROM stock_balance FOR UPDATE")
        waiting = pool.submit(blocked_assignment)
        stuck = None
        for _ in range(500):
            stuck = (
                db[0]
                .execute(
                    "SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
                    "AND wait_event_type='Lock'"
                )
                .fetchone()
            )
            if stuck:
                break
            holder.execute("SELECT pg_sleep(0.02)")
        try:
            assert stuck, "the assignment never waited on the balance"
            holder.execute("SELECT 1 FROM stock_layer FOR UPDATE NOWAIT")
        finally:
            holder.rollback()
        assert waiting.result(timeout=20).quantity == -1
