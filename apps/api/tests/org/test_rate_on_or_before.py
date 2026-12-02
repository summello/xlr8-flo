"""E15-S01: latest published rate on or before a date, in rate_for's direction."""

from datetime import date
from decimal import Decimal

import pytest

from flo.modules.org.fx import FxRateMissing, rate_on_or_before
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database
from tests.org.test_fx import fx_db as fx_db

FRIDAY = date(2026, 10, 2)


def seed(db, day, **rates):
    for quote, rate in rates.items():
        db.connection.execute(
            "INSERT INTO fx_rate (base, quote, rate, effective_date, source, fetched_at) "
            "VALUES ('EUR', %s, %s, %s, 'ECB', now())",
            (quote, Decimal(rate), day),
        )


def lookup(db, frm, to, on):
    return rate_on_or_before(db.connection, frm, to, on)


def test_direction_is_units_of_to_per_one_from(fx_db):
    seed(fx_db, FRIDAY, USD="1.10")
    assert Decimal(lookup(fx_db, "EUR", "USD", FRIDAY).rate) == Decimal("1.10")
    assert Decimal(lookup(fx_db, "USD", "EUR", FRIDAY).rate) == Decimal(1) / Decimal("1.10")


def test_weekend_and_multi_day_gap_use_the_latest_earlier_date(fx_db):
    seed(fx_db, FRIDAY, USD="1.10", GBP="0.85")
    assert lookup(fx_db, "USD", "GBP", date(2026, 10, 4)).effective_date == FRIDAY
    gap = lookup(fx_db, "USD", "GBP", date(2026, 10, 9))
    assert gap.effective_date == FRIDAY
    assert gap.source == "ECB"
    assert Decimal(gap.rate) == Decimal("0.85") / Decimal("1.10")


def test_a_missing_leg_on_the_latest_date_falls_back_to_a_date_with_both(fx_db):
    seed(fx_db, date(2026, 9, 30), USD="1.10", GBP="0.85")
    seed(fx_db, FRIDAY, USD="1.20")  # GBP not published that day
    assert lookup(fx_db, "USD", "GBP", FRIDAY).effective_date == date(2026, 9, 30)


def test_identity_and_nothing_published(fx_db):
    assert lookup(fx_db, "USD", "USD", FRIDAY).rate == "1"
    with pytest.raises(FxRateMissing):
        lookup(fx_db, "EUR", "USD", FRIDAY)
    seed(fx_db, date(2026, 10, 5), USD="1.10")
    with pytest.raises(FxRateMissing):  # only a later date exists
        lookup(fx_db, "EUR", "USD", FRIDAY)
