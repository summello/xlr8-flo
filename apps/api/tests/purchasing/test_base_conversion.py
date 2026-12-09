"""A PO's base-currency conversion: recorded at draft, submit and issue (E15-S11)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from time import monotonic, sleep

import psycopg
import pytest

from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.purchasing import fx
from flo.modules.purchasing.fx import backfill, record_base_conversion
from flo.modules.purchasing.schemas import PoLinePatch, PoPatch
from tests.authz.conftest import ROOT, load_migration
from tests.purchasing import test_issue
from tests.purchasing.test_po_approval import decide_po, publish, submit
from tests.purchasing.test_purchase_orders import address, create, pos, ready
from tests.purchasing.test_transmission import foreign_po, issued_po
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import connection_url
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.sourcing import test_award
from tests.sourcing.test_award import scene
from tests.sourcing.test_cancel_supersede import approved_award
from tests.sourcing.test_comparison import deadline_ago, rate_date_of
from tests.sourcing.test_comparison import fx as seed_fx
from tests.sourcing.test_rfq import refused, sql

MON, NEXT_MON, TUE, WED = date(2026, 1, 5), date(2026, 1, 12), date(2026, 1, 13), date(2026, 1, 14)


def eur_po(db, monkeypatch, qty="2"):
    """A EUR draft (the org base is USD): 7.50 EUR a unit; today is MON, EUR 1 = USD 1.10."""
    real = test_award.quoted
    monkeypatch.setattr(
        test_award, "quoted", lambda db, rfq, vid, currency, **kw: real(db, rfq, vid, "EUR", **kw)
    )
    rfq, _, _, [a, _b] = scene(db, prices=("7.5", "9"))
    deadline_ago(db, rfq, 5)
    seed_fx(db, rate_date_of(db, rfq), USD="1.1")  # the award's own rate day
    award_id = approved_award(db, rfq, a, "5").id
    address(db, sql(db, "SELECT unit_id FROM rfq WHERE id=%s", (rfq.id,))[0][0])
    for day, rate in ((MON, "1.10"), (NEXT_MON, "1.20"), (TUE, "1.25")):
        seed_fx(db, day, USD=rate)
    publish(db)
    today(monkeypatch, MON)
    return create(db, rfq, a, award_id, qty)


def today(monkeypatch, day):
    monkeypatch.setattr(fx, "today", lambda: day)


def base(db, po):
    return sql(
        db,
        "SELECT base_stage, base_rate, base_rate_date, base_total, base_frozen_at "
        "FROM purchase_order WHERE id=%s",
        (po.id,),
    )[0]


def history(db, po):
    return sql(
        db,
        "SELECT stage, rate, rate_date, total, base_total FROM po_base_conversion "
        "WHERE po_id=%s ORDER BY recorded_at, id",
        (po.id,),
    )


def line_bases(db, po):
    return [r[0] for r in sql(db, "SELECT line_total_base FROM po_line WHERE po_id=%s", (po.id,))]


def test_the_conversion_is_recorded_at_each_stage_and_frozen_at_issue(lifecycle_db, monkeypatch):
    db, _ = lifecycle_db
    po = eur_po(db, monkeypatch)  # 2 x 7.50 = 15.00 EUR
    # draft: today's rate (MON), the sum of rounded lines, one history row, one audit row
    assert base(db, po)[:4] == ("draft", Decimal("1.10"), MON, Decimal("16.5"))
    assert line_bases(db, po) == [Decimal("16.5")]
    assert history(db, po) == [("draft", Decimal("1.10"), MON, Decimal("15"), Decimal("16.5"))]
    assert sql(db, "SELECT count(*) FROM audit_log WHERE action='po.base_conversion'") == [(1,)]
    read = pos(db).get(po.id)
    assert (read.base.currency, Decimal(read.base.rate), read.base.stage) == (
        "USD",
        Decimal("1.10"),
        "draft",
    )
    assert (read.base.total, read.base.frozen_at) == ("16.5000", None)
    assert read.lines[0].line_total_base == "16.5000"

    # a draft line edit follows the recorded rate: no new rate, no history row
    today(monkeypatch, NEXT_MON)
    with_edit = pos(db).update(
        po.id, PoPatch(lines=[PoLinePatch(line_no=1, quantity="3")]), '"1"'
    )  # 3 x 7.50 = 22.50 EUR
    assert with_edit.base.total == "24.7500" and Decimal(with_edit.base.rate) == Decimal("1.10")
    assert len(history(db, po)) == 1

    # a missing rate or base currency refuses the submit and writes nothing
    today(monkeypatch, date(2020, 1, 1))
    error = refused(lambda: submit(db, po))
    assert error.checks["problem"] == "fx_rate_unavailable"
    assert "No ECB rate exists for EUR to USD on or before 2020-01-01" in error.detail
    assert sql(db, "SELECT status FROM purchase_order WHERE id=%s", (po.id,)) == [("draft",)]
    assert len(history(db, po)) == 1
    today(monkeypatch, NEXT_MON)

    # submit: a new stage at the new rate, amounts recomputed
    assert submit(db, po).base.stage == "submit"
    assert base(db, po)[:4] == ("submit", Decimal("1.20"), NEXT_MON, Decimal("27"))
    assert [h[0] for h in history(db, po)] == ["draft", "submit"]
    assert history(db, po)[0][1:] == (Decimal("1.10"), MON, Decimal("15"), Decimal("16.5"))

    # reject, back to draft: the submit conversion stays; the next submit adds a row
    decide_po(db, po, "reject")
    assert base(db, po)[0] == "submit"
    submit(db, po)
    assert [h[0] for h in history(db, po)] == ["draft", "submit", "submit"]
    decide_po(db, po)
    version = str(sql(db, "SELECT version FROM purchase_order WHERE id=%s", (po.id,))[0][0])

    # issue on a Wednesday with no rate of its own: the Tuesday rate; a failed transition: nothing
    today(monkeypatch, WED)
    with monkeypatch.context() as patch:
        from flo.modules.purchasing import issue as issue_module

        def boom(*args, **kwargs):
            raise ProblemError(issue_module.ErrorCode.CONFLICT, detail="after the conversion")

        patch.setattr(issue_module, "transition", boom)
        refused(lambda: test_issue.run(db, po, version, send_email=False))
    assert base(db, po)[0] == "submit" and len(history(db, po)) == 3
    today(monkeypatch, date(2020, 1, 1))
    assert (
        refused(lambda: test_issue.run(db, po, version, send_email=False)).checks["problem"]
        == "fx_rate_unavailable"
    )
    assert sql(db, "SELECT status FROM purchase_order WHERE id=%s", (po.id,)) == [("approved",)]
    today(monkeypatch, WED)
    issued = test_issue.run(db, po, version, send_email=False)
    stage, rate, rate_date, total, frozen = base(db, po)
    assert (stage, rate, rate_date, total) == (
        "issue",
        Decimal("1.25"),
        TUE,
        Decimal("28.13"),
    )  # 22.50 x 1.25 = 28.125, HALF_UP
    assert frozen is not None and issued.base.frozen_at == frozen
    assert [h[0] for h in history(db, po)] == ["draft", "submit", "submit", "issue"]
    assert [r.stage for r in pos(db).base_conversions(po.id)] == [
        "draft",
        "submit",
        "submit",
        "issue",
    ]  # oldest first

    # frozen: nothing re-records, and the trigger refuses a raw write
    with tenant_transaction(db[0], Scope(db[1])), pytest.raises(RuntimeError):
        record_base_conversion(db[0], Scope(db[1]), po.id, "submit", db[3])
    with pytest.raises(psycopg.errors.CheckViolation, match="base_conversion_frozen"):
        sql(db, "UPDATE purchase_order SET base_rate = 2 WHERE id=%s RETURNING 1", (po.id,))


def test_a_missing_rate_or_base_currency_refuses_create_and_writes_nothing(
    lifecycle_db, monkeypatch
):
    db, _ = lifecycle_db
    po = eur_po(db, monkeypatch)
    before = (
        sql(db, "SELECT count(*) FROM purchase_order"),
        sql(db, "SELECT count(*) FROM po_base_conversion"),
        sql(db, "SELECT ordered_qty FROM award_line"),
    )
    today(monkeypatch, date(2020, 1, 1))
    error = refused(lambda: create_again(db, po))
    assert error.checks["problem"] == "fx_rate_unavailable"
    assert "cannot be drafted" in error.detail
    after = (
        sql(db, "SELECT count(*) FROM purchase_order"),
        sql(db, "SELECT count(*) FROM po_base_conversion"),
        sql(db, "SELECT ordered_qty FROM award_line"),
    )
    assert after == before  # the quantity hold rolled back with it
    today(monkeypatch, MON)
    sql(db, "UPDATE organization SET base_currency=NULL WHERE id=%s RETURNING 1", (db[1],))
    assert refused(lambda: create_again(db, po)).checks["problem"] == "base_currency_unset"


def create_again(db, po):
    rfq = type("R", (), {"id": sql(db, "SELECT rfq_id FROM award")[0][0]})
    vendor, award = sql(db, "SELECT vendor_id, award_id FROM purchase_order")[0]
    return create(db, rfq, vendor, award, "1")


@pytest.mark.parametrize(("base_code", "usd_rate"), [("JPY", "150"), ("KWD", "0.3333")])
def test_header_is_the_sum_of_rounded_lines_in_any_exponent(
    lifecycle_db, monkeypatch, base_code, usd_rate
):
    db, _ = lifecycle_db
    rfq, _, a, _, award_id, _ = ready(db)
    po = create(db, rfq, a, award_id, "4")
    # same currency: rate 1, nothing to convert
    read = pos(db).get(po.id)
    assert read.base.rate == "1" and Decimal(read.base.total) == Decimal(read.total)
    assert sql(db, "SELECT base_rate_source FROM purchase_order")[0][0] == "identity"
    # two cent-sized lines at a half-cent rate: round(a) + round(b) differs from round(a + b)
    test_issue.split(db, po)
    sql(db, "UPDATE po_line SET line_total=0.01 RETURNING 1")
    sql(db, "UPDATE organization SET base_currency=%s WHERE id=%s RETURNING 1", (base_code, db[1]))
    seed_fx(db, MON, USD="1", **{base_code: usd_rate})
    today(monkeypatch, MON)
    with tenant_transaction(db[0], Scope(db[1])):
        record_base_conversion(db[0], Scope(db[1]), po.id, "submit", db[3])
    lines = line_bases(db, po)
    assert len(lines) == 2 and sum(lines) == base(db, po)[3]
    exponent = Decimal("1") if base_code == "JPY" else Decimal("0.001")
    per_line = (Decimal("0.01") * Decimal(usd_rate)).quantize(exponent, rounding="ROUND_HALF_UP")
    assert lines == [per_line, per_line]
    one_rounding = (Decimal("0.02") * Decimal(usd_rate)).quantize(
        exponent, rounding="ROUND_HALF_UP"
    )
    assert sum(lines) != one_rounding  # rounding the document total would not reconcile


def test_a_change_order_revision_records_one_frozen_conversion(lifecycle_db):
    from tests.purchasing.test_po_reads import revise

    db, _ = lifecycle_db
    po = issued_po(db)
    old = (base(db, po), history(db, po))
    new_id = revise(db, po)
    new = type("P", (), {"id": new_id})
    assert base(db, new)[0] == "issue" and base(db, new)[4] is not None
    assert [h[0] for h in history(db, new)] == ["issue"]
    assert line_bases(db, new)[0] is not None
    assert (base(db, po), history(db, po)) == old  # the superseded order never changes


def test_the_history_is_append_only_and_the_freeze_is_enforced_by_two_triggers(lifecycle_db):
    db, _ = lifecycle_db
    po = issued_po(db)
    conn = db[0]
    for statement in (
        "UPDATE po_base_conversion SET total = 1 RETURNING 1",
        "DELETE FROM po_base_conversion RETURNING 1",
    ):
        with pytest.raises(psycopg.Error):
            sql(db, statement)
    with pytest.raises(psycopg.Error):
        conn.execute("TRUNCATE po_base_conversion")
    # the frozen trigger refuses first, by its own message
    for column, value in (("base_rate", "base_rate + 1"), ("base_total", "0")):
        with pytest.raises(psycopg.errors.CheckViolation, match="base_conversion_frozen"):
            sql(
                db,
                f"UPDATE purchase_order SET {column} = {value} WHERE id=%s RETURNING 1",
                (po.id,),
            )
    # with it off, the 0090 trigger still refuses a base_* change once frozen, or any other
    conn.execute("ALTER TABLE purchase_order DISABLE TRIGGER purchase_order_base_frozen")
    try:
        for column, value in (("base_rate", "base_rate + 1"), ("terms", "'x'")):
            with pytest.raises(psycopg.errors.CheckViolation, match="issued_is_immutable"):
                sql(
                    db,
                    f"UPDATE purchase_order SET {column} = {value} WHERE id=%s RETURNING 1",
                    (po.id,),
                )
        with pytest.raises(psycopg.errors.CheckViolation, match="issued_is_immutable"):
            sql(db, "UPDATE po_line SET line_total_base = 1 WHERE po_id=%s RETURNING 1", (po.id,))
    finally:
        conn.execute("ALTER TABLE purchase_order ENABLE TRIGGER purchase_order_base_frozen")


def as_m3(db, *statements):
    """Make every PO look like an M3 row: no conversion at all (triggers off for the reset)."""
    conn = db[0]
    for table in ("purchase_order", "po_line", "po_base_conversion"):
        conn.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
    try:
        conn.execute("DELETE FROM po_base_conversion")
        conn.execute(
            "UPDATE purchase_order SET base_currency=NULL, base_rate=NULL, base_rate_date=NULL, "
            "base_rate_source=NULL, base_stage=NULL, base_total=NULL, base_frozen_at=NULL"
        )
        conn.execute("UPDATE po_line SET line_total_base = NULL")
        for statement, params in statements:
            conn.execute(statement, params)
    finally:
        for table in ("purchase_order", "po_line", "po_base_conversion"):
            conn.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


def test_the_backfill_fills_m3_orders_once_across_tenants(lifecycle_db, caplog):
    db, _ = lifecycle_db
    rfq, _, a, _, award_id, _ = ready(db, qty="10", awarded="10")
    issued = create(db, rfq, a, award_id, "4")
    test_issue.approve(db, issued)
    test_issue.run(db, issued, send_email=False)
    draft = create(db, rfq, a, award_id, "2")
    cancelled = create(db, rfq, a, award_id, "1")
    sql(db, "UPDATE purchase_order SET status='cancelled' WHERE id=%s RETURNING 1", (cancelled.id,))
    missing = create(db, rfq, a, award_id, "1")
    sql(db, "UPDATE purchase_order SET currency='GBP' WHERE id=%s RETURNING 1", (missing.id,))
    foreign = foreign_po(db)  # a draft of the other tenant
    sql(db, "UPDATE organization SET base_currency='USD' WHERE id=%s RETURNING 1", (db[2],))
    # the issued order is EUR, sent on a day whose rate differs from today's
    sent = datetime(2026, 1, 16, 9, 30, tzinfo=UTC)
    as_m3(
        db,
        ("UPDATE purchase_order SET currency='EUR', issued_at=%s WHERE id=%s", (sent, issued.id)),
    )
    seed_fx(db, date(2026, 1, 16), USD="1.4")  # no GBP rate anywhere: `missing` is skipped

    with caplog.at_level("WARNING"):
        assert backfill(db[0]) == 3  # issued, draft and the foreign draft
    stage, rate, rate_date, total, frozen = base(db, issued)
    assert (stage, rate, rate_date, frozen) == ("issue", Decimal("1.4"), date(2026, 1, 16), sent)
    assert total == sum(line_bases(db, issued))
    assert base(db, draft)[0] == "draft" and base(db, cancelled)[0] is None
    assert base(db, missing)[0] is None
    assert any(
        getattr(r, "business_monitor", "") == "po_base_backfill_skipped" for r in caplog.records
    )
    with tenant_transaction(db[0], Scope(db[2])):  # the other tenant's own order was filled too
        assert db[0].execute(
            "SELECT base_stage FROM purchase_order WHERE id=%s", (foreign,)
        ).fetchall() == [("draft",)]
    assert len(history(db, issued)) == 1 and len(history(db, draft)) == 1
    # a second run finds nothing new, and the frozen order stays frozen
    rows = sql(db, "SELECT count(*) FROM po_base_conversion")
    assert backfill(db[0]) == 0
    assert sql(db, "SELECT count(*) FROM po_base_conversion") == rows
    with pytest.raises(psycopg.errors.CheckViolation, match="base_conversion_frozen"):
        sql(db, "UPDATE purchase_order SET base_rate = 2 WHERE id=%s RETURNING 1", (issued.id,))


def test_the_backfill_locks_the_header_before_the_lines(lifecycle_db):
    db, _ = lifecycle_db
    rfq, _, a, _, award_id, _ = ready(db)
    po = create(db, rfq, a, award_id, "4")
    as_m3(db)
    url = connection_url(db[0])

    def run_backfill():
        with psycopg.connect(url, autocommit=True) as conn:
            return backfill(conn)

    with ThreadPoolExecutor(1) as pool, psycopg.connect(url, autocommit=True) as live:
        with live.transaction():  # a draft edit: header lock first, then the lines
            live.execute("SELECT set_config('app.org_id', %s, true)", (str(db[1]),))
            live.execute("SELECT 1 FROM purchase_order WHERE id=%s FOR UPDATE", (po.id,))
            running = pool.submit(run_backfill)
            waiting = (
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            deadline = monotonic() + 20
            while sql(db, waiting) == [(0,)]:
                assert monotonic() < deadline and not running.done()
                sleep(0.05)
            # plant: the back-fill touching lines before the header deadlocks or times out here
            live.execute("SET LOCAL lock_timeout = '3s'")
            live.execute("UPDATE po_line SET tax = tax WHERE po_id=%s", (po.id,))
        assert running.result(timeout=30) == 1
    assert base(db, po)[0] == "draft" and len(history(db, po)) == 1


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        ("base_total = NULL", "purchase_order_base_all_or_none"),
        ("base_frozen_at = now()", "purchase_order_base_frozen_stage"),
    ],
)
def test_a_partial_conversion_or_an_early_freeze_is_refused(lifecycle_db, statement, constraint):
    db, _ = lifecycle_db
    rfq, _, a, _, award_id, _ = ready(db)
    po = create(db, rfq, a, award_id, "4")  # a draft: no immutability trigger in the way
    with pytest.raises(psycopg.errors.CheckViolation, match=constraint):
        sql(db, f"UPDATE purchase_order SET {statement} WHERE id=%s RETURNING 1", (po.id,))


def test_down_then_up_keeps_the_orders_and_drops_the_conversions(lifecycle_db):
    db, _ = lifecycle_db
    po = issued_po(db)
    lines = sql(db, "SELECT line_no, line_total FROM po_line WHERE po_id=%s", (po.id,))
    migration = load_migration(ROOT / "migrations/20261202_0097_po_base_conversion.py", "base-0097")
    assert migration.down_revision == "20261202_0094"
    migration.downgrade(db[0])
    try:
        assert sql(db, "SELECT status FROM purchase_order WHERE id=%s", (po.id,)) == [("issued",)]
        assert sql(db, "SELECT to_regclass('po_base_conversion')") == [(None,)]
        with pytest.raises(psycopg.Error):  # the 0090 immutability is back, columns gone
            sql(db, "SELECT base_total FROM purchase_order")
    finally:
        migration.upgrade(db[0])
    assert sql(db, "SELECT line_no, line_total FROM po_line WHERE po_id=%s", (po.id,)) == lines
    assert base(db, po)[0] is None and history(db, po) == []  # dropped by design (# irreversible)
