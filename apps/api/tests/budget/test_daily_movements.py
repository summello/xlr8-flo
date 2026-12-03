"""E15-S02: the ledger reads behind reporting summaries."""

from datetime import date
from decimal import Decimal

from flo.kernel.tenancy.context import Scope
from flo.modules.budget.service import (
    daily_movements,
    ledger_entry_count,
    ledger_watermark,
    project_rollup_key,
)
from tests.reporting.test_summaries import active, post
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit


def test_daily_movements_group_by_project_bucket_and_day(header_db):
    db = header_db
    bu = unit(db)
    row = active(db, bu)
    day = date(2026, 5, 10)
    post(db, row, amount="100", day=day)
    post(db, row, "reservation", "30", day=day)
    post(db, row, "reservation", "5.5", day=day)
    post(db, row, amount="1", day=date(2026, 5, 11))
    scope = Scope(db[1])
    found = {(m.bucket, m.effective_date.day): m for m in daily_movements(db[0], scope)}
    assert {k: (m.amount, m.entries) for k, m in found.items()} == {
        ("allocated", 10): (Decimal(100), 1),
        ("reserved", 10): (Decimal("35.5"), 2),
        ("allocated", 11): (Decimal(1), 1),
    }
    assert {(m.project_id, m.unit_id, m.abandoned, m.currency) for m in found.values()} == {
        (row.id, bu.id, False, "USD")
    }
    assert ledger_watermark(db[0], scope) == (
        ledger_entry_count(db[0], scope),
        project_rollup_key(db[0], scope),
    )
    assert ledger_entry_count(db[0], scope) == 4
    assert daily_movements(db[0], Scope(db[2])) == []
    assert ledger_entry_count(db[0], Scope(db[2])) == 0
