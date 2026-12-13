"""Fixed assets from an issued PO line: cost split, lineage, limits, authorization (E14-S06)."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import AssetPatch, AssetsFromPo
from flo.modules.assets.service import AssetService
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService
from flo.modules.purchasing.schemas import PoChangeCreate, PoLinePatch, PoPatch
from flo.modules.purchasing.service import PurchaseOrderService
from tests.assets.test_warehouses import bu
from tests.isolation.test_real_sessions import client, headers, login
from tests.purchasing.test_changes import (
    changes,
    decide_change,
    line,
    open_change,
    publish_change,
    submit,
)
from tests.purchasing.test_issue import approve, run
from tests.purchasing.test_purchase_orders import create, pos, ready
from tests.purchasing.test_transmission import foreign_po
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import connection_url, settings
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.sourcing.test_rfq import refused, sql
from tests.vendors.test_vendors import regrant


def today() -> date:
    """Read at each call: a run that crosses midnight UTC issues its orders "tomorrow"."""
    return datetime.now(UTC).date()


def draft_po(db, qty="3", total="1000"):
    """A draft PO of one line whose landed total is `total` (the org base is USD, rate 1)."""
    rfq, _, vendor, _, award_id, unit_id = ready(db)
    # the tax that lifts the line to `total` must not need more budget than was reserved
    OrgService(db[0], Scope(db[1]), db[3]).set_setting(
        "tax.consumes_budget", SettingPut(value=False, unit_id=unit_id)
    )
    po = create(db, rfq, vendor, award_id, qty)
    [row] = po.lines
    tax = Decimal(total) - Decimal(row.price) - Decimal(row.freight)
    pos(db).update(po.id, PoPatch(lines=[PoLinePatch(line_no=1, tax=str(tax))]), '"1"')
    return po


def issued(db, qty="3", total="1000"):
    po = draft_po(db, qty, total)
    approve(db, po)
    run(db, po, "2")
    return pos(db).get(po.id)


def assets(db, connection=None, config=None):
    return AssetService(connection or db[0], Scope(db[1]), db[3], config or settings(db[0]))


def request(po_id, quantity, **extra):
    return AssetsFromPo(
        po_id=po_id, line_no=1, quantity=quantity, acquisition_date=today(), **extra
    )


def make(db, po_id, quantity, **extra):
    with correlation_context("assets"):
        return assets(db).create_from_po(request(po_id, quantity, **extra)).items


def costs(db):
    return [r[0] for r in sql(db, "SELECT purchase_cost FROM fixed_asset ORDER BY asset_number")]


def total_of(db):
    return sql(db, "SELECT count(*) FROM fixed_asset")[0][0]


def problem(call):
    return refused(call).checks["problem"]


def change(db, po_id, **edit):
    """Apply a material change to line 1 through approval; the id of the new revision."""
    po = pos(db).get(po_id)
    drafted = open_change(db, po, lines=[line(**edit)])
    decide_change(db, submit(db, drafted))
    [(new,)] = sql(db, "SELECT result_po_id FROM po_change WHERE id=%s", (drafted.id,))
    assert new is not None
    return new


def tax_for(db, po_id, total):
    [row] = pos(db).get(po_id).lines
    return str(Decimal(total) - Decimal(row.price) - Decimal(row.freight))


def force_status(db, po_id, status):
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("SET LOCAL session_replication_role = replica")  # past the lifecycle trigger
        db[0].execute("UPDATE purchase_order SET status=%s WHERE id=%s", (status, po_id))


def test_three_units_split_the_line_and_carry_the_lineage(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    made = make(db, po.id, 3, serial_numbers=["a", "b", "c"])
    # plant: quantize(L / Q) per asset makes the sum 999.99
    assert [a.purchase_cost for a in made] == [
        Decimal("333.33"),
        Decimal("333.34"),
        Decimal("333.33"),
    ]
    assert sum(a.purchase_cost for a in made) == Decimal(1000)
    [source] = po.lines
    for asset, serial in zip(made, "abc", strict=True):
        assert (asset.po_id, asset.po_line_no, asset.project_id) == (po.id, 1, source.project_id)
        assert (asset.currency, asset.unit_id, asset.serial_number) == ("USD", po.unit_id, serial)
        assert asset.description == source.description
    assert len({a.asset_number for a in made}) == 3
    refusal = refused(lambda: make(db, po.id, 1))
    assert (refusal.checks["problem"], refusal.checks["remaining"]) == ("po_line_exhausted", "0")
    audit = sql(db, "SELECT after FROM audit_log WHERE action='asset.create_from_po' ORDER BY id")
    assert len(audit) == 3
    assert (audit[1][0]["k"], audit[1][0]["R"], audit[1][0]["revision"]) == (2, 3, 0)
    assert Decimal(audit[0][0]["L"]) == 1000 and Decimal(audit[0][0]["S"]) == 0


def test_batches_reconcile_to_the_line(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    make(db, po.id, 1)
    make(db, po.id, 2)
    got = costs(db)
    assert sum(got) == Decimal(1000) and max(got) - min(got) <= Decimal("0.01")
    read = assets(db).po_line_assets(po.id, 1)
    assert (read.created, read.allocated, read.variance, read.currency) == (3, 1000, 0, "USD")


def test_a_zero_decimal_base_currency_splits_in_whole_units(lifecycle_db, monkeypatch):
    db, _ = lifecycle_db
    po = issued(db)
    real = PurchaseOrderService.asset_source
    monkeypatch.setattr(
        PurchaseOrderService,
        "asset_source",
        lambda self, *a: real(self, *a).model_copy(update={"base_currency": "JPY"}),
    )
    make(db, po.id, 3)
    got = costs(db)
    assert sum(got) == Decimal(1000) and all(c == c.to_integral_value() for c in got)


def test_a_lower_revision_splits_only_what_is_left(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 1)
    new = change(db, po.id, tax=tax_for(db, po.id, "900"))
    assert problem(lambda: make(db, po.id, 1)) == "po_superseded"
    assert assets(db).po_line_assets(new, 1).variance is None
    # plant: splitting L instead of the pool makes these sum to 600.00
    assert sum(a.purchase_cost for a in make(db, new, 2)) == Decimal("566.67")
    assert sum(costs(db)) == Decimal(900)


def test_a_line_lowered_below_what_is_allocated_refuses(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 1)
    new = change(db, po.id, tax=tax_for(db, po.id, "300"))
    assert problem(lambda: make(db, new, 1)) == "po_line_overallocated"
    assert total_of(db) == 1


def test_a_later_increase_never_revises_a_cost_and_shows_as_variance(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 3)
    new = change(db, po.id, tax=tax_for(db, po.id, "1100"))
    assert sum(costs(db)) == Decimal(1000)
    read = assets(db).po_line_assets(new, 1)
    assert (read.allocated, read.line_total_base, read.variance) == (1000, 1100, 100)


def test_assets_of_earlier_revisions_count_against_the_line(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 3)
    # a quantity change re-derives the tax from the bid: restate it so the line stays above 1000
    new = change(db, po.id, quantity="5", tax="1000")
    # plant: counting only the current revision would leave 5
    assert refused(lambda: make(db, new, 3)).checks["remaining"] == "2"
    assert len(make(db, new, 2)) == 2
    assert assets(db).po_line_assets(po.id, 1).created == 5  # the chain, from any revision


def test_only_issued_orders_with_whole_quantities_make_assets(lifecycle_db):
    db, _ = lifecycle_db
    po = draft_po(db)
    assert problem(lambda: make(db, po.id, 1)) == "po_not_issued"
    approve(db, po)
    assert problem(lambda: make(db, po.id, 1)) == "po_not_issued"
    run(db, po, "2")
    refused_line = refused(
        lambda: assets(db).create_from_po(request(po.id, 1).model_copy(update={"line_no": 9})),
        ErrorCode.NOT_FOUND,
    )
    assert refused_line.checks["problem"] == "po_line_not_found"
    early = request(po.id, 1).model_copy(update={"acquisition_date": today() - timedelta(days=1)})
    refusal = refused(lambda: assets(db).create_from_po(early), ErrorCode.VALIDATION_FAILED)
    assert refusal.checks["problem"] == "acquisition_before_issue"
    # no lifecycle action reaches these until goods receipt, so set the stored row itself
    for status in ("partially_delivered", "delivered", "accepted"):
        force_status(db, po.id, status)
        assert len(make(db, po.id, 1)) == 1
    force_status(db, po.id, "closed")
    assert problem(lambda: make(db, po.id, 1)) == "po_line_exhausted"  # eligible, but used up
    assert total_of(db) == 3


def test_a_cancelled_order_makes_no_assets(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    sql(
        db,
        "UPDATE purchase_order SET status='cancelled', version=version+1 WHERE id=%s RETURNING 1",
        (po.id,),
    )
    assert problem(lambda: make(db, po.id, 1)) == "po_not_issued"


def test_a_fractional_line_is_not_countable(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db, qty="2.5")
    assert problem(lambda: make(db, po.id, 1)) == "po_line_not_countable"


@pytest.mark.parametrize("serials", (["a"], ["a", "a"], ["a", " a "], ["a", ""]))
def test_serial_numbers_match_the_quantity_and_differ(serials):
    with pytest.raises(ValueError):
        request(uuid4(), 2, serial_numbers=serials)


def test_lineage_and_cost_never_change(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    [asset] = make(db, po.id, 1)
    for patch, field in (
        (AssetPatch(purchase_cost=Decimal(1), currency="USD"), "purchase_cost"),
        (AssetPatch(purchase_cost=None, currency=None), "purchase_cost"),
        (AssetPatch(project_id=None), "project_id"),
    ):
        error = refused(lambda: assets(db).update(asset.id, patch, '"1"'))
        assert (error.checks["problem"], error.checks["field"]) == ("po_sourced_locked", field)
    assert assets(db).update(asset.id, AssetPatch(serial_number="S"), '"1"').row_version == 2
    for column, value in (  # plant: dropping a column from the trigger lets its update through
        ("purchase_cost", "1"),
        ("currency", "EUR"),
        ("project_id", None),
        ("unit_id", uuid4()),
        ("po_line_no", 2),
    ):
        with pytest.raises(psycopg.errors.CheckViolation, match="po_sourced_locked"):
            sql(
                db,
                f"UPDATE fixed_asset SET {column}=%s WHERE id=%s RETURNING 1",  # noqa: S608
                (value, asset.id),
            )
    manual = uuid4()
    sql(
        db,
        "INSERT INTO fixed_asset (id, org_id, unit_id, asset_number, description, created_by) "
        "VALUES (%s,%s,%s,'M-1','Manual',%s) RETURNING 1",
        (manual, db[1], po.unit_id, db[3]),
    )
    sql(
        db,
        "UPDATE fixed_asset SET purchase_cost=1, currency='USD' WHERE id=%s RETURNING 1",
        (manual,),
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="po_sourced_locked"):
        sql(
            db,
            "UPDATE fixed_asset SET po_id=%s, po_line_no=1 WHERE id=%s RETURNING 1",
            (po.id, manual),
        )


def _waiting(db):
    return sql(
        db,
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname=current_database() AND wait_event_type='Lock'",
    )[0][0]


def _until(done, seconds=15):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def test_two_requests_for_the_last_units_create_exactly_one_batch(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    url, config = connection_url(db[0]), settings(db[0])  # `db[0]` is not thread-safe
    body = request(po.id, 2)

    def work(_):
        with psycopg.connect(url, autocommit=True) as conn, correlation_context("race"):
            try:
                assets(db, conn, config).create_from_po(body)
                return "created"
            except ProblemError as exc:
                return exc.checks["problem"]

    with ThreadPoolExecutor(2) as pool:
        with psycopg.connect(url, autocommit=True) as holder:
            with tenant_transaction(holder, Scope(db[1])):
                holder.execute("SELECT 1 FROM purchase_order WHERE id=%s FOR UPDATE", (po.id,))
                results = [pool.submit(work, n) for n in range(2)]
                _until(lambda: _waiting(db) == 2)  # both are behind the header lock
        # plant: counting without the header lock lets both create
        assert sorted(r.result(timeout=30) for r in results) == ["created", "po_line_exhausted"]
    assert total_of(db) == 2


def test_a_change_order_waits_for_the_asset_transaction(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    url = connection_url(db[0])

    def amend():
        with psycopg.connect(url, autocommit=True) as conn, correlation_context("change"):
            return changes(db, conn).create(po.id, PoChangeCreate()).status

    with ThreadPoolExecutor(1) as pool:
        with psycopg.connect(url, autocommit=True) as conn:
            with tenant_transaction(conn, Scope(db[1])), correlation_context("assets"):
                assets(db, conn).create_from_po(request(po.id, 1))
                pending = pool.submit(amend)
                _until(lambda: _waiting(db) == 1)
                assert not pending.done()
        assert pending.result(timeout=30) == "draft"


async def post(browser, body, key=None):
    return await browser.request(
        "POST", "/api/v1/assets/from-po", json=body, headers=headers(browser, key or uuid4().hex)
    )


def wire(po_id, quantity=1):
    return {
        "po_id": str(po_id),
        "line_no": 1,
        "quantity": quantity,
        "acquisition_date": str(today()),
    }


def test_both_permissions_are_needed_and_a_replay_creates_nothing(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    read = f"/api/v1/assets/from-po/{po.id}/lines/1"
    holder = BASELINE_ROLE_PERMISSIONS["warehouse-asset-user"]
    assert "asset.create" in holder and "purchase_order.view" not in holder

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            for held, target in (
                (list(holder), bu(po.unit_id)),  # plant: drop the view dependency -> 201
                (["purchase_order.view", "asset.view"], bu(po.unit_id)),
            ):
                regrant(db, held, target)
                assert (await post(browser, wire(po.id))).status_code == 403
                assert (await browser.get(read)).status_code == 403
            assert total_of(db) == 0
            regrant(
                db,
                ["asset.create", "asset.edit", "purchase_order.view", "asset.view"],
                bu(po.unit_id),
            )
            first = await post(browser, wire(po.id, 2), "same-key")
            assert first.status_code == 201, first.text
            replay = await post(browser, wire(po.id, 2), "same-key")
            assert replay.status_code == 201 and replay.json() == first.json()
            assert total_of(db) == 2
            line_read = (await browser.get(read)).json()
            assert (line_read["created"], line_read["variance"]) == (2, None)
            listed = await browser.get(f"/api/v1/assets?po_id={po.id}&po_line_no=1")
            assert listed.json()["total"] == 2
            assert (await browser.get(f"/api/v1/assets?po_id={po.id}&po_line_no=2")).json()[
                "total"
            ] == 0
            patched = await browser.request(
                "PATCH",
                f"/api/v1/assets/{first.json()['items'][0]['id']}",
                json={"purchase_cost": "1", "currency": "USD"},
                headers=headers(browser, uuid4().hex) | {"If-Match": '"1"'},
            )
            assert patched.status_code == 409, patched.text
            assert patched.json()["checks"]["problem"] == "po_sourced_locked"
            over = await post(browser, wire(po.id, 2))
            assert (over.status_code, over.json()["checks"]["remaining"]) == (409, "1")

    asyncio.run(scenario())


def test_from_po_routes_conceal_foreign_tenants(lifecycle_db):
    db, _ = lifecycle_db
    issued(db)
    other = foreign_po(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await post(browser, wire(other))).status_code == 404
            got = await browser.get(f"/api/v1/assets/from-po/{other}/lines/1")
            assert got.status_code == 404
            assert (await browser.get(f"/api/v1/assets?po_id={other}")).json()["rows"] == []

    asyncio.run(scenario())
    assert total_of(db) == 0
