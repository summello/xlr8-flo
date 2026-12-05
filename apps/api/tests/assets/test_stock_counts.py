"""Stock counts, their approval and valuation (E14-S07, AST-010, AST-003, D-37, D-38)."""

import random
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from time import sleep
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import CountApprove, CountCreate, CountReject
from flo.modules.assets.service import StockService
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService
from tests.assets.test_fifo_override import hold
from tests.assets.test_stock import audits, call, item, on_hand, rows, run
from tests.assets.test_stock_concurrency import race
from tests.assets.test_valuation import balance, dispose, receive, reconciles, setup
from tests.assets.test_warehouses import ALL, bu, seed
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_vendors import regrant, unit

KEY = "stock.adjustment_approval_threshold"


def second_person(db):
    """An approver who is not the requester."""
    other = uuid4()
    db[0].execute(
        "INSERT INTO identity (id, email, password_hash) VALUES (%s, %s, %s)",
        (other, f"{other.hex}@example.test", "$argon2id$stock-count-placeholder"),
    )
    return other


def service(db, actor=None):
    return StockService(db[0], Scope(db[1]), actor or db[3])


def threshold(db, value):
    OrgService(db[0], Scope(db[1]), db[3]).set_setting(KEY, SettingPut(value=value))


def count(db, wid, bolt, counted, cost=None, **extra):
    body = CountCreate(
        item_id=bolt,
        counted_quantity=Decimal(counted),
        unit_cost=None if cost is None else Decimal(cost),
        reason="Cycle count",
        **extra,
    )
    return service(db).count(wid, body)


def approve(db, wid, made, actor):
    return service(db, actor).approve_count(wid, made.id, CountApprove())


def movement(db, movement_id):
    return rows(
        db,
        "SELECT kind, quantity, value, unit_cost, currency, source_type, source_id, reason, "
        "reference, location_id FROM stock_movement WHERE id=%s",
        movement_id,
    )[0]


def layers(db, wid, bolt):
    return rows(
        db,
        "SELECT origin_receipt_id, quantity_remaining FROM stock_layer WHERE warehouse_id=%s "
        "AND item_id=%s AND quantity_remaining > 0 ORDER BY received_at, id",
        wid,
        bolt,
    )


def layered(db):
    bad = rows(
        db,
        "SELECT 1 FROM stock_balance b WHERE b.quantity <> (SELECT "
        "coalesce(sum(l.quantity_remaining),0) FROM stock_layer l WHERE l.org_id=b.org_id "
        "AND l.warehouse_id=b.warehouse_id AND l.item_id=b.item_id)",
    )
    assert bad == []


def problem(error):
    return error.value.checks["problem"]


def written(db):
    return rows(
        db,
        "SELECT (SELECT count(*) FROM stock_count), (SELECT count(*) FROM stock_movement), "
        "(SELECT coalesce(sum(value),0) FROM stock_balance)",
    )[0]


def test_setting_accepts_only_a_non_negative_decimal_string_at_org_level(header_db):
    db = header_db
    plant = unit(db, "BU")
    org = OrgService(db[0], Scope(db[1]), db[3])
    assert org.effective_setting(plant.id, KEY).value is None
    for good in ("10.00", "0", "99999999999999.9999", None):
        threshold(db, good)
        assert org.effective_setting(plant.id, KEY).value == good
    for bad in ("-1", "abc", 10.5, 10, "1.00001", "1e3", "100000000000000", "", " 1"):
        with pytest.raises(ProblemError) as refused:
            threshold(db, bad)
        assert problem(refused) == "invalid_setting_value", bad
    with pytest.raises(ProblemError) as refused:
        org.set_setting(KEY, SettingPut(value="1", unit_id=plant.id))
    assert problem(refused) == "org_only_setting"


def test_a_loss_without_a_threshold_posts_at_the_average_and_takes_oldest_layers(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    first = receive(db, w1, bolt, "2", "1")
    second = receive(db, w1, bolt, "48", "1")
    made = count(db, w1, bolt, "47", reference="Sheet 9")
    assert (made.status, made.requires_approval, made.threshold) == ("posted", False, None)
    assert (made.delta, made.estimated_value, made.unit_cost) == (-3, Decimal("-3.00"), None)
    assert (made.decided_by, made.decided_at) == (db[3], made.requested_at)
    assert movement(db, made.movement_id) == (
        "adjustment",
        -3,
        Decimal("-3.00"),
        None,
        None,
        "count",
        made.id,
        "Cycle count",
        "Sheet 9",
        None,
    )
    assert balance(db, w1, bolt) == (47, Decimal("47.00"))
    taken = service(db).lineage(w1, made.movement_id)
    assert {(o.origin_receipt_id, o.quantity) for o in taken} == {(first.id, 2), (second.id, 1)}
    assert layers(db, w1, bolt) == [(second.id, 47)]
    assert audits(db)[-1] == "stock.count.posted"
    assert rows(db, "SELECT count(*) FROM ledger_entry") == [(0,)]
    reconciles(db)
    layered(db)


def test_a_matching_count_and_a_missing_reason_write_nothing(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "3", "1")
    before = written(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            body = {"item_id": str(bolt), "counted_quantity": "3", "reason": "Count"}
            got = await call(browser, "POST", w1, "/counts", body)
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "count_matches")
            for bad in (
                {"item_id": str(bolt), "counted_quantity": "2"},
                body | {"reason": "   "},
                body | {"counted_quantity": "-1"},
                body | {"counted_quantity": "1.00001"},
                body | {"counted_quantity": "2", "extra": 1},
            ):
                assert (await call(browser, "POST", w1, "/counts", bad)).status_code == 422, bad

    run(scenario)
    assert written(db) == before


def test_a_gain_comes_in_at_the_average_as_its_own_newest_layer(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    first = receive(db, w1, bolt, "5", "2")
    second = receive(db, w1, bolt, "5", "3")  # 10 worth 25.00
    made = count(db, w1, bolt, "12")
    assert (made.estimated_value, made.unit_cost) == (Decimal("5.00"), Decimal("2.5000"))
    assert movement(db, made.movement_id)[1:5] == (2, Decimal("5.00"), Decimal("2.5000"), "USD")
    assert balance(db, w1, bolt) == (12, Decimal("30.00"))
    assert service(db).stock(w1).rows[0].average_cost == Decimal("2.5000")
    assert layers(db, w1, bolt) == [(first.id, 5), (second.id, 5), (made.movement_id, 2)]
    lineage = service(db).lineage(w1, made.movement_id)
    assert [(row.origin_receipt_id, row.receipt.unit_cost) for row in lineage] == [
        (made.movement_id, Decimal("2.5000"))
    ]
    reconciles(db)
    layered(db)


def test_a_gain_on_an_empty_shelf_takes_the_stated_cost(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    with pytest.raises(ProblemError) as refused:
        count(db, w1, bolt, "2")
    assert problem(refused) == "unit_cost_required"
    with pytest.raises(ProblemError) as refused:
        count(db, w1, bolt, "2", "4.005")
    assert refused.value.errors[0].field == "unit_cost"
    assert written(db) == (0, 0, 0)
    made = count(db, w1, bolt, "2", "4.00")
    assert (made.estimated_value, balance(db, w1, bolt)) == (8, (2, 8))
    for counted in ("1", "3"):  # a loss, then a gain while stock is held
        with pytest.raises(ProblemError) as refused:
            count(db, w1, bolt, counted, "4")
        assert problem(refused) == "unit_cost_not_applicable"
    reconciles(db)
    layered(db)


def test_the_threshold_is_compared_with_the_size_of_the_value(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "100", "1")
    threshold(db, "10.00")
    small = count(db, w1, bolt, "97")  # 3.00 lost
    assert (small.status, small.requires_approval, small.threshold) == ("posted", False, 10)
    before = written(db)
    big = count(db, w1, bolt, "85")  # 12.00 lost
    assert (big.status, big.requires_approval, big.movement_id) == ("pending", True, None)
    assert (big.decided_by, big.decided_at, big.estimated_value) == (None, None, -12)
    assert balance(db, w1, bolt) == (97, 97)
    assert written(db) == (before[0] + 1, before[1], before[2])
    assert audits(db)[-1] == "stock.count.requested"
    exact = count(db, w1, bolt, "107")  # exactly 10.00 found
    assert exact.status == "pending"
    threshold(db, None)  # a later change rewrites nothing
    kept = service(db).get_count(w1, big.id)
    assert (kept.status, kept.threshold) == ("pending", 10)


def test_approval_applies_the_counted_difference_to_the_stock_as_it_is_now(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "10", "1")
    threshold(db, "0")
    made = count(db, w1, bolt, "7", reference="Sheet 1")
    receive(db, w1, bolt, "10", "3")  # 20 worth 40.00 by the time of approval
    approver = second_person(db)
    done = service(db, approver).approve_count(w1, made.id, CountApprove(note=" Checked "))
    assert (done.status, done.decided_by, done.decision_note) == ("posted", approver, "Checked")
    assert done.estimated_value == -3
    assert movement(db, done.movement_id)[1:3] == (-3, -6)
    assert movement(db, done.movement_id)[5:9] == ("count", made.id, "Cycle count", "Sheet 1")
    assert balance(db, w1, bolt) == (17, 34)
    after = rows(db, "SELECT after FROM audit_log WHERE action='stock.count.approved'")[0][0]
    assert (Decimal(after["estimated_value"]), Decimal(after["posted_value"])) == (-3, -6)
    with pytest.raises(ProblemError) as refused:
        approve(db, w1, made, approver)
    assert problem(refused) == "count_decided"
    reconciles(db)
    layered(db)


def test_the_requester_cannot_decide_and_a_rejection_moves_nothing(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "10", "1")
    posted = count(db, w1, bolt, "9")
    threshold(db, "0")
    made = count(db, w1, bolt, "4")
    before = (written(db), audits(db))
    for target in (made, posted):  # self-approval is refused before the status is looked at
        with pytest.raises(ProblemError) as refused:
            approve(db, w1, target, db[3])
        assert (refused.value.code, problem(refused)) == (ErrorCode.FORBIDDEN, "self_approval")
    with pytest.raises(ProblemError) as refused:
        service(db).reject_count(w1, made.id, CountReject(note="No"))
    assert problem(refused) == "self_approval"
    assert (written(db), audits(db)) == before
    other = second_person(db)
    gone = service(db, other).reject_count(w1, made.id, CountReject(note="Recount"))
    assert (gone.status, gone.decided_by, gone.decision_note, gone.movement_id) == (
        "rejected",
        other,
        "Recount",
        None,
    )
    assert gone.decided_at is not None and balance(db, w1, bolt) == (9, 9)
    assert audits(db)[-1] == "stock.count.rejected"
    with pytest.raises(ProblemError) as refused:
        approve(db, w1, made, other)
    assert problem(refused) == "count_decided"


def test_a_loss_larger_than_what_is_left_stays_pending(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "10", "1")
    threshold(db, "0")
    made = count(db, w1, bolt, "4")  # 6 missing
    dispose(db, w1, bolt, "5")
    before = written(db)
    with pytest.raises(ProblemError) as refused:
        approve(db, w1, made, second_person(db))
    assert problem(refused) == "insufficient_stock"
    assert written(db) == before
    assert service(db).get_count(w1, made.id).status == "pending"


def test_a_pending_gain_uses_the_stored_cost_only_when_the_shelf_is_empty(header_db):
    db = header_db
    (w1, w2), bolt = setup(db, "W1", "W2")
    for wid in (w1, w2):
        receive(db, wid, bolt, "5", "2")
        receive(db, wid, bolt, "5", "3")
    threshold(db, "0")
    empty, stocked = count(db, w1, bolt, "12"), count(db, w2, bolt, "12")
    assert empty.unit_cost == Decimal("2.5000")
    dispose(db, w1, bolt, "10")
    receive(db, w2, bolt, "10", "6.50")  # 20 worth 90.00, average 4.50
    approver = second_person(db)
    assert movement(db, approve(db, w1, empty, approver).movement_id)[1:3] == (2, 5)
    assert movement(db, approve(db, w2, stocked, approver).movement_id)[1:3] == (2, 9)
    assert balance(db, w1, bolt) == (2, 5)
    reconciles(db)
    layered(db)


def test_a_seeded_mix_keeps_value_and_layers_reconciled(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    pick = random.Random(7)
    for _ in range(40):
        held = on_hand(db, w1, bolt)
        action = pick.choice(("receive", "dispose", "count"))
        if action == "receive":
            receive(db, w1, bolt, str(pick.randint(1, 9)), f"{pick.randint(1, 999) / 100:.2f}")
        elif action == "dispose" and held:
            dispose(db, w1, bolt, str(pick.randint(1, int(held))))
        else:
            counted = pick.randint(0, int(held) + 5)
            if counted != held:
                count(db, w1, bolt, str(counted), "3.33" if not held else None)
        reconciles(db)
        layered(db)
    assert rows(db, "SELECT count(*) > 0 FROM stock_count") == [(True,)]
    assert rows(db, "SELECT count(*) FROM ledger_entry") == [(0,)]


def test_two_concurrent_approvals_of_one_count_post_once(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "10", "1")
    threshold(db, "0")
    made = count(db, w1, bolt, "7")
    approver = second_person(db)
    start = Barrier(3)

    def go(i):
        with (
            psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
            correlation_context(f"approve-{i}"),
        ):
            start.wait()
            try:
                return StockService(conn, Scope(db[1]), approver).approve_count(
                    w1, made.id, CountApprove()
                )
            except ProblemError as exc:
                return exc

    # hold the balance row so both approvals are mid-flight before either can commit
    with psycopg.connect(connection_url(db[0])) as holder, ThreadPoolExecutor(2) as pool:
        holder.execute("SELECT set_config('app.org_id', %s, true)", (str(db[1]),))
        holder.execute("SELECT 1 FROM stock_balance FOR UPDATE")
        jobs = [pool.submit(go, i) for i in range(2)]
        start.wait()
        with psycopg.connect(connection_url(db[0]), autocommit=True) as watcher:
            for _ in range(500):
                waiting = watcher.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                    "AND wait_event_type='Lock'"
                ).fetchone()[0]
                if waiting == 2:
                    break
                sleep(0.01)
        holder.rollback()
        results = [job.result(timeout=30) for job in jobs]

    refused = [r for r in results if isinstance(r, ProblemError)]
    assert len(refused) == 1 and refused[0].checks == {"problem": "count_decided"}, results
    assert rows(db, "SELECT count(*) FROM stock_movement WHERE kind='adjustment'") == [(1,)]
    assert balance(db, w1, bolt) == (7, 7)


def test_two_concurrent_loss_counts_are_valued_on_the_locked_balance(header_db):
    db = header_db
    (w1,), bolt = setup(db, "W1")
    receive(db, w1, bolt, "2", "3.33")
    receive(db, w1, bolt, "8", "3.34")

    def to(counted):
        body = CountCreate(item_id=bolt, counted_quantity=Decimal(counted), reason="Count")
        return lambda svc: svc.count(w1, body)

    results = race(db, [to("7"), to("4")])
    assert not [r for r in results if isinstance(r, ProblemError)], results
    # commit order, not requested_at (transaction start): the first saw the 10 received
    first, last = sorted(results, key=lambda r: r.on_hand_at_count != 10)
    assert last.on_hand_at_count == first.counted_quantity  # the second saw the first's result
    assert on_hand(db, w1, bolt) == last.counted_quantity
    reconciles(db)
    layered(db)


def test_counts_follow_the_authorization_convention_per_role(header_db):
    db = header_db
    plant, elsewhere = unit(db, "BU"), unit(db, "ELSE")
    w1 = seed(db, plant.id, "W1").id
    bolt = item(db, plant.id)
    receive(db, w1, bolt, "100", "1")
    threshold(db, "0")
    other = second_person(db)
    body = CountCreate(item_id=bolt, counted_quantity=Decimal(90), reason="Count")
    made = service(db, other).count(w1, body)
    data = {"item_id": str(bolt), "counted_quantity": "80", "reason": "Count"}
    decisions = [(f"/counts/{made.id}/approve", {}), (f"/counts/{made.id}/reject", {"note": "n"})]

    assert {
        code
        for code, granted in BASELINE_ROLE_PERMISSIONS.items()
        if "stock.adjust.approve" in granted
    } == {"organization-administrator"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def status(method, suffix, payload=None):
                return (await call(browser, method, w1, suffix, payload)).status_code

            async def expect(reads, entry, decide):
                assert await status("GET", "/counts") == reads
                assert await status("GET", f"/counts/{made.id}") == reads
                assert await status("POST", "/counts", data) == entry
                for suffix, payload in decisions:
                    assert await status("POST", suffix, payload) == decide, suffix

            hold(db, "warehouse-asset-user", bu(plant.id))
            before = written(db)[1]
            await expect(200, 201, 403)
            regrant(db, ["asset.view"], bu(plant.id))
            await expect(200, 403, 403)
            regrant(db, ALL, bu(elsewhere.id))  # nothing at this unit
            await expect(404, 404, 404)
            assert written(db)[1] == before
            regrant(db, ["asset.view", "stock.adjust.approve"], bu(plant.id))
            assert await status("POST", f"/counts/{made.id}/reject", {}) == 422  # note required
            got = await call(browser, "POST", w1, f"/counts/{made.id}/approve", {})
            assert got.status_code == 200, got.text
            assert got.json()["status"] == "posted"
            pending = await call(browser, "GET", w1, "/counts", params={"status": "pending"})
            assert [r["counted_quantity"] for r in pending.json()["rows"]] == ["80.0000"]
            page = (await call(browser, "GET", w1, "/counts", params={"page_size": 1})).json()
            rest = await call(
                browser,
                "GET",
                w1,
                "/counts",
                params={"page_size": 1, "cursor": page["next_cursor"]},
            )
            assert rest.json()["rows"][0]["id"] == str(made.id)
            assert rest.json()["next_cursor"] is None
            assert await status("GET", f"/counts/{uuid4()}") == 404
            bad = await call(browser, "GET", w1, "/counts", params={"status": "nope"})
            assert bad.status_code == 422

    run(scenario)


def test_count_routes_conceal_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    foreign = seed(db, theirs.id, "TW", org=db[2]).id
    their_item = item(db, theirs.id, org=db[2])
    mine = unit(db, "BU")
    w1, w2 = seed(db, mine.id, "W1").id, seed(db, mine.id, "W2").id
    bolt = item(db, mine.id)
    receive(db, w2, bolt, "5", "1")
    elsewhere = count(db, w2, bolt, "4")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            data = {"item_id": str(their_item), "counted_quantity": "1", "reason": "x"}
            for wid, made in ((foreign, uuid4()), (w1, elsewhere.id)):
                assert (await call(browser, "GET", wid, f"/counts/{made}")).status_code == 404
                for suffix, payload in (("approve", {}), ("reject", {"note": "n"})):
                    got = await browser.post(
                        f"/api/v1/warehouses/{wid}/stock/counts/{made}/{suffix}",
                        json=payload,
                        headers=headers(browser, uuid4().hex),
                    )
                    assert got.status_code == 404, (wid, suffix, got.text)
            assert (await call(browser, "GET", foreign, "/counts")).status_code == 404
            assert (await call(browser, "POST", foreign, "/counts", data)).status_code == 404
            got = await call(browser, "POST", w1, "/counts", data)  # their item, my warehouse
            assert got.status_code == 422

    run(scenario)
    with tenant_transaction(db[0], Scope(db[2])):
        theirs_only = "SELECT count(*) FROM stock_count WHERE org_id=%s"
        assert db[0].execute(theirs_only, (db[2],)).fetchone()[0] == 0
