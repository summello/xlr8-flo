"""E15-S05 (RPT-004, BUD-009): movement per time bucket from the daily summary."""

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

import flo.kernel.authz
from flo.api.health import app
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.models import LedgerBucket, LedgerType
from flo.modules.budget.service import balance_query, bounds, post_entry, reverse_entry
from flo.modules.identity.models import AuthorizationTarget
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.org.fiscal import CalendarPut, FiscalService
from flo.modules.reporting import service
from flo.modules.reporting.schemas import KpiScope
from tests.isolation.test_real_sessions import client, login
from tests.reporting.test_row_authorization import (
    bu,
    granted,
    holder,
    on_project,
    organization_grant,
    viewer,
)
from tests.reporting.test_summaries import active, post, refresh
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import sql

ORG = KpiScope(kind="organization", id=None)
RATE = Decimal("1.10")
BUCKETS = ("allocated", "reserved", "committed", "actual")
AS_OF = date(2026, 6, 30)
GRAINS = ("year", "quarter", "fiscal_period", "month", "week")
# (grain, period, from, to): windows covering every posting, one per grain
WINDOWS = [
    ("year", "range", date(2026, 3, 31), date(2026, 7, 1)),
    ("quarter", "fiscal_year", None, None),
    ("fiscal_period", "fiscal_year", None, None),
    ("month", "range", date(2026, 3, 1), date(2026, 7, 31)),
    ("week", "range", date(2026, 6, 22), date(2026, 7, 5)),
    ("range", "ytd", None, None),
]


@pytest.fixture
def timeline(header_db):
    db = header_db
    FiscalService(db[0], Scope(db[1]), db[3]).set_calendar(CalendarPut(start_month=4))
    bu_a, bu_b = unit(db, "A"), unit(db, "B")
    pa = active(db, bu_a)
    rows = {
        "PA": pa,
        "SA": active(db, bu_a, parent=pa),
        "PB": active(db, bu_b, currency="EUR"),
        "GONE": active(db, bu_a),
        "PX": active(db, unit(db, "X", org=db[2]), org=db[2]),
    }
    post(db, pa, "allocation", "1000", date(2026, 3, 31))
    reservation = post(db, pa, "reservation", "100", date(2026, 4, 1))
    post(db, pa, "commitment", "40", date(2026, 4, 14))
    actual = post(db, pa, "actual", "11", date(2026, 6, 28))  # a Sunday
    post_entry(
        db[0],
        Scope(db[1]),
        project_id=pa.id,
        entry_type=LedgerType.RELEASE,
        bucket=LedgerBucket.RESERVED,
        amount=Decimal("-30"),
        releases_entry_id=reservation.id,
        currency="USD",
        source_type="system",
        source_id=None,
        effective_date=date(2026, 6, 29),
        actor_id=db[3],
        department_code="D",
        ledger_account_code="L",
        idempotency_key=uuid4().hex,
    )
    post(db, pa, "adjustment", "5", date(2026, 6, 30))
    post_entry(
        db[0],
        Scope(db[1]),
        project_id=pa.id,
        entry_type=LedgerType.TRANSFER,
        amount=Decimal("7"),
        transfer_group_id=uuid4(),
        currency="USD",
        source_type="system",
        source_id=None,
        effective_date=date(2026, 7, 1),
        actor_id=db[3],
        department_code="D",
        ledger_account_code="L",
        idempotency_key=uuid4().hex,
        reason="Time series transfer leg",
    )
    reverse_entry(
        db[0],
        Scope(db[1]),
        entry_id=actual.id,
        actor_id=db[3],
        effective_date=date(2026, 6, 30),
        reason="Time series reversal",
        idempotency_key=uuid4().hex,
    )
    for n, name in enumerate(("SA", "PB", "GONE"), start=1):
        for day in (date(2026, 6, 30), date(2026, 7, 1)):
            post(db, rows[name], "allocation", str(100 * n), day)
            post(db, rows[name], "actual", str(n), day)
    post(db, rows["PX"], "allocation", "8000", date(2026, 6, 30), org=db[2])
    sql(
        db,
        "UPDATE project SET status='abandoned', source_requisition_id=gen_random_uuid() "
        "WHERE id=%s RETURNING id",
        (rows["GONE"].id,),
    )
    db[0].execute(
        "INSERT INTO fx_rate (base, quote, rate, effective_date, source, fetched_at) "
        "VALUES ('EUR', 'USD', %s, CURRENT_DATE - 1, 'ECB', now())",
        (RATE,),
    )
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = {str(code): role for code, role in identity.seed_baseline_roles().items()}
    return SimpleNamespace(db=db, bu_a=bu_a, bu_b=bu_b, identity=identity, roles=roles, **rows)


@pytest.fixture
def world(timeline):
    assert refresh(timeline.db) == "refreshed"
    assert refresh(timeline.db, org=timeline.db[2]) == "refreshed"
    return timeline


def series(
    w,
    grant,
    target=ORG,
    grain="month",
    period="fiscal_year",
    as_of=AS_OF,
    start=None,
    end=None,
    org=None,
):
    return service.time_series(
        w.db[0], Scope(org or w.db[1]), target, grain, period, as_of, start, end, granted=grant
    )


def read(w, target=ORG, **kwargs):
    return series(w, organization_grant(w), target, **kwargs)


def project_scope(row):
    return KpiScope(kind="project", id=row.id)


def unit_scope(row):
    return KpiScope(kind="unit", id=row.id)


def shape(result):
    return [(b.starts_on, b.ends_on, b.fiscal_year, b.number) for b in result.buckets]


def amounts(bucket):
    return tuple(getattr(bucket, name) for name in (*BUCKETS, "available"))


def live(w, row, bucket, period="range"):
    """The ledger's own figure for the bucket (balance_query), as five strings."""
    got = (
        balance_query(w.db[0], Scope(w.db[1]), row.id, period, bucket.ends_on, None, bucket.ends_on)
        if period == "life"
        else balance_query(
            w.db[0], Scope(w.db[1]), row.id, "range", None, bucket.starts_on, bucket.ends_on
        )
    )
    return tuple(getattr(got, name) for name in (*BUCKETS, "available"))


def zeros():
    return ("0.0000",) * 5


# Windows and grains


def test_year_grain_splits_at_the_fiscal_year_start(world):
    r = read(
        world,
        grain="year",
        period="range",
        as_of=None,
        start=date(2026, 3, 31),
        end=date(2026, 7, 1),
    )
    assert shape(r) == [
        (date(2026, 3, 31), date(2026, 3, 31), 2026, None),
        (date(2026, 4, 1), date(2026, 7, 1), 2027, None),
    ]


def test_quarters_are_fiscal_and_hold_their_entries(world):
    r = read(world, grain="quarter")
    assert [(b.starts_on, b.ends_on, b.fiscal_year, b.number) for b in r.buckets] == [
        (date(2026, 4, 1), date(2026, 6, 30), 2027, 1),
        (date(2026, 7, 1), date(2026, 9, 30), 2027, 2),
        (date(2026, 10, 1), date(2026, 12, 31), 2027, 3),
        (date(2027, 1, 1), date(2027, 3, 31), 2027, 4),
    ]
    q1 = series(world, organization_grant(world), project_scope(world.PA), "quarter").buckets
    assert q1[0].allocated == "5.0000"  # the 31 Mar allocation is fiscal year 2026
    assert q1[0].reserved == "70.0000" and q1[0].committed == "40.0000"
    assert q1[1].allocated == "7.0000"
    assert amounts(q1[2]) == amounts(q1[3]) == zeros()


def test_fiscal_periods_equal_the_generated_periods(world):
    r = read(world, grain="fiscal_period")
    periods = FiscalService(world.db[0], Scope(world.db[1])).list_periods(2027)
    assert shape(r) == [(p.starts_on, p.ends_on, p.fiscal_year, p.period_no) for p in periods]
    assert len(r.buckets) == 12


def test_months_are_clipped_and_empty_months_are_zero(world):
    r = read(
        world,
        grain="month",
        period="range",
        as_of=None,
        start=date(2026, 4, 15),
        end=date(2026, 7, 1),
    )
    assert shape(r) == [
        (date(2026, 4, 15), date(2026, 4, 30), None, 4),
        (date(2026, 5, 1), date(2026, 5, 31), None, 5),
        (date(2026, 6, 1), date(2026, 6, 30), None, 6),
        (date(2026, 7, 1), date(2026, 7, 1), None, 7),
    ]
    pa = series(
        world,
        organization_grant(world),
        project_scope(world.PA),
        "month",
        "range",
        None,
        date(2026, 4, 15),
        date(2026, 7, 1),
    ).buckets
    assert amounts(pa[0]) == zeros()  # the 14 Apr commitment is before the window
    assert amounts(pa[1]) == zeros()


def test_weeks_are_iso_monday_to_sunday(world):
    r = series(
        world,
        organization_grant(world),
        project_scope(world.PA),
        "week",
        "range",
        None,
        date(2026, 6, 22),
        date(2026, 7, 5),
    )
    assert shape(r) == [
        (date(2026, 6, 22), date(2026, 6, 28), None, 26),
        (date(2026, 6, 29), date(2026, 7, 5), None, 27),
    ]
    assert r.buckets[0].actual == "11.0000"  # Sunday 28 Jun
    assert r.buckets[1].actual == "-11.0000" and r.buckets[1].reserved == "-30.0000"


@pytest.mark.parametrize(("grain", "period", "start", "end"), WINDOWS)
def test_buckets_cover_the_window_in_order_without_gaps(world, grain, period, start, end):
    r = (
        read(world, grain=grain, period=period, start=None, end=None)
        if False
        else series(world, organization_grant(world), ORG, grain, period, AS_OF, start, end)
    )
    lower, upper = bounds(world.db[0], Scope(world.db[1]), period, AS_OF, start, end)
    assert r.buckets[0].starts_on == lower and r.buckets[-1].ends_on == upper
    assert (r.range.start, r.range.end) == (lower, upper)
    assert all(
        a.ends_on + timedelta(days=1) == b.starts_on
        for a, b in zip(r.buckets, r.buckets[1:], strict=False)
    )


@pytest.mark.parametrize("period", ["mtd", "qtd", "ytd", "fiscal_year"])
def test_grain_range_is_one_bucket_equal_to_the_period(world, period):
    r = read(world, grain="range", period=period)
    lower, upper = bounds(world.db[0], Scope(world.db[1]), period, AS_OF, None, None)
    assert [(b.starts_on, b.ends_on) for b in r.buckets] == [(lower, upper)]


def test_life_to_date_is_one_open_bucket(world):
    r = read(world, grain="range", period="life")
    assert [(b.starts_on, b.ends_on) for b in r.buckets] == [(None, AS_OF)]
    assert r.range.start is None and r.as_of == AS_OF


def test_life_has_no_buckets_but_one(world):
    with pytest.raises(ProblemError) as refused:
        read(world, grain="month", period="life")
    assert refused.value.checks == {"problem": "unsupported_period"}
    assert refused.value.errors[0].field == "period"


@pytest.mark.parametrize(
    ("start", "end"), [(date(2026, 5, 2), date(2026, 5, 1)), (date(2000, 1, 1), date(2021, 1, 2))]
)
def test_a_bad_range_is_refused(world, start, end):
    with pytest.raises(ProblemError) as refused:
        read(world, grain="month", period="range", as_of=None, start=start, end=end)
    assert refused.value.errors[0].field == "range"


def test_reading_generates_no_fiscal_periods(world):
    r = read(
        world,
        grain="fiscal_period",
        period="range",
        as_of=None,
        start=date(2029, 4, 1),
        end=date(2030, 3, 31),
    )
    assert len(r.buckets) == 12 and all(amounts(b) == zeros() for b in r.buckets)
    assert FiscalService(world.db[0], Scope(world.db[1])).list_periods(2030) == []


def test_as_of_defaults_to_the_database_utc_date(world):
    today = world.db[0].execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    assert read(world, grain="range", period="mtd", as_of=None).as_of == today


# Amounts reconcile to the ledger


@pytest.mark.parametrize(("grain", "period", "start", "end"), WINDOWS)
@pytest.mark.parametrize("name", ["PA", "PB"])
def test_a_project_series_equals_its_balance_query(world, name, grain, period, start, end):
    row = getattr(world, name)
    r = series(
        world, organization_grant(world), project_scope(row), grain, period, AS_OF, start, end
    )
    assert r.currency == row.currency and r.fx == []
    assert any(amounts(b) != zeros() for b in r.buckets)
    for b in r.buckets:
        assert amounts(b) == live(world, row, b)


def test_a_life_bucket_equals_the_life_balance(world):
    r = series(world, organization_grant(world), project_scope(world.PA), "range", "life")
    assert amounts(r.buckets[0]) == live(world, world.PA, r.buckets[0], "life")


def test_a_unit_series_sums_its_own_projects_only(world):
    r = read(
        world,
        target=unit_scope(world.bu_a),
        grain="month",
        period="range",
        as_of=None,
        start=date(2026, 3, 1),
        end=date(2026, 7, 31),
    )
    assert r.fx == [] and r.currency == "USD"
    for b in r.buckets:
        want = [live(world, world.PA, b), live(world, world.SA, b)]
        assert amounts(b)[:4] == tuple(
            format(sum(Decimal(w[i]) for w in want), ".4f") for i in range(4)
        )


def test_an_organization_series_converts_each_bucket_at_todays_rate(world):
    r = read(
        world,
        grain="month",
        period="range",
        as_of=None,
        start=date(2026, 3, 1),
        end=date(2026, 7, 31),
    )
    assert r.currency == "USD" and [f.from_currency for f in r.fx] == ["EUR"]
    for b in r.buckets:
        usd, eur = [live(world, x, b) for x in (world.PA, world.SA)], live(world, world.PB, b)
        want = [
            sum(Decimal(u[i]) for u in usd) + quantize(Decimal(eur[i]) * RATE, "USD")
            for i in range(4)
        ]
        assert amounts(b)[:4] == tuple(format(v, ".4f") for v in want)
        assert amounts(b)[4] == format(want[0] - (want[1] + want[2] + want[3]), ".4f")


def test_no_fx_when_no_foreign_row_is_in_the_window(world):
    r = read(
        world,
        target=unit_scope(world.bu_a),
        grain="month",
        period="range",
        as_of=None,
        start=date(2026, 3, 1),
        end=date(2026, 5, 31),
    )
    assert r.fx == []
    r = read(
        world,
        grain="month",
        period="range",
        as_of=None,
        start=date(2026, 4, 1),
        end=date(2026, 5, 31),
    )
    assert r.fx == []


def test_an_abandoned_project_read_directly_counts_its_own_rows(world):
    r = series(world, organization_grant(world), project_scope(world.GONE), "range", "life")
    assert r.buckets[0].allocated == "300.0000"


def test_an_unset_base_currency_blocks_the_organization_not_a_project(world):
    with tenant_transaction(world.db[0], Scope(world.db[1])):
        world.db[0].execute("UPDATE organization SET base_currency = NULL")
    with pytest.raises(ProblemError) as refused:
        read(world)
    assert refused.value.checks == {"problem": "base_currency_unset"}
    assert read(world, target=project_scope(world.PA)).currency == "USD"


# Freshness


def test_an_unrefreshed_organization_has_no_buckets(timeline):
    r = read(timeline)
    assert r.buckets == [] and r.summary.status == "never"


def test_a_new_posting_is_stale_until_the_refresh(world):
    before = read(world, target=project_scope(world.PA))
    assert before.summary.status == "current"
    post(world.db, world.PA, "actual", "1", date(2026, 6, 30))
    stale = read(world, target=project_scope(world.PA))
    assert stale.summary.status == "stale" and stale.buckets == before.buckets
    assert refresh(world.db) == "refreshed"
    fresh = read(world, target=project_scope(world.PA))
    assert fresh.summary.status == "current"
    june = next(b for b in fresh.buckets if b.number == 6)
    assert (
        Decimal(june.actual) == Decimal(next(b for b in before.buckets if b.number == 6).actual) + 1
    )


# Row authorization


def test_a_unit_holder_reading_the_organization_sees_its_projects_only(world):
    r = series(world, viewer(world, bu(world.bu_a)))
    assert r.fx == []
    assert [amounts(b) for b in r.buckets] == [
        amounts(b) for b in read(world, target=unit_scope(world.bu_a)).buckets
    ]


def test_a_sub_project_holder_cannot_read_the_parent(world):
    grant = viewer(world, on_project(world.SA))
    with pytest.raises(ProblemError) as refused:
        series(world, grant, project_scope(world.PA))
    assert refused.value.code == ErrorCode.NOT_FOUND
    own = series(world, grant, project_scope(world.SA), "range", "life")
    assert own.buckets[0].allocated == "100.0000"


def test_a_reader_with_no_grant_sees_zeros_in_every_bucket(world):
    r = series(world, viewer(world, bu(world.bu_a), "requestor"))
    full = read(world)
    assert shape(r) == shape(full) and r.fx == []
    assert all(amounts(b) == zeros() for b in r.buckets)


def test_revocation_applies_at_the_next_read(world):
    user, assignment = holder(world, "executive-viewer", bu(world.bu_a))
    assert any(amounts(b) != zeros() for b in series(world, granted(world, user)).buckets)
    assert world.identity.revoke_role(assignment.id)
    assert all(amounts(b) == zeros() for b in series(world, granted(world, user)).buckets)


def test_a_forged_grant_never_crosses_the_tenant(world):
    forged = GrantedScopes(world.db[3], True, frozenset(), frozenset())
    r = series(world, forged, org=world.db[2], grain="range", period="life")
    assert r.buckets[0].allocated == "8000.0000"
    for target in (unit_scope(world.bu_a), project_scope(world.PA)):
        with pytest.raises(ProblemError) as refused:
            series(world, forged, target, org=world.db[2])
        assert refused.value.code == ErrorCode.NOT_FOUND


# Routes

PATH = "/api/v1/reporting/time-series"


def route_reads(w, role, target):
    db = w.db

    async def reads():
        async with client(app) as browser:
            await login(browser)
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                )
            w.identity.grant_role(db[3], w.roles[role].id, target)
            base = {"grain": "month", "period": "fiscal_year", "as_of": str(AS_OF)}
            return [
                await browser.get(PATH, params=base | extra)
                for extra in (
                    {},
                    {"unit_id": str(w.bu_a.id)},
                    {"unit_id": str(w.bu_b.id)},
                    {"project_id": str(w.PA.id)},
                    {"project_id": str(w.PB.id)},
                )
            ]

    return asyncio.run(reads())


READERS = (
    "organization-administrator",
    "project-administrator",
    "project-manager",
    "budget-finance-user",
    "auditor",
    "executive-viewer",
)
OTHERS = (
    "purchasing-user",
    "requestor",
    "approver",
    "sourcing-specialist",
    "vendor-manager",
    "warehouse-asset-user",
)


@pytest.mark.parametrize(
    ("role", "statuses"),
    [(r, (403, 200, 404, 200, 404)) for r in READERS]
    + [(r, (403, 403, 404, 403, 404)) for r in OTHERS],
)
def test_route_matrix_for_a_role_at_one_unit(world, role, statuses):
    responses = route_reads(world, role, bu(world.bu_a))
    assert tuple(r.status_code for r in responses) == statuses, [r.text for r in responses]
    if statuses[1] == 200:
        want = read(world, target=unit_scope(world.bu_a))
        body = responses[1].json()
        assert [b["allocated"] for b in body["buckets"]] == [b.allocated for b in want.buckets]
        assert body["summary"]["status"] == "current"


@pytest.mark.parametrize("role", READERS)
def test_an_organization_grant_reads_the_organization_series(world, role):
    response = route_reads(world, role, AuthorizationTarget.organization(world.db[1]))[0]
    assert response.status_code == 200, response.text
    assert [b["allocated"] for b in response.json()["buckets"]] == [
        b.allocated for b in read(world).buckets
    ]


def test_rows_are_filtered_even_if_the_target_guard_passes(world, monkeypatch):
    monkeypatch.setattr(flo.kernel.authz, "_decide", lambda *_: None)
    response = route_reads(world, "executive-viewer", bu(world.bu_a))[0]
    assert response.status_code == 200, response.text
    want = read(world, target=unit_scope(world.bu_a))
    assert [b["allocated"] for b in response.json()["buckets"]] == [
        b.allocated for b in want.buckets
    ]


def test_foreign_tenant_is_404(world):
    px = world.PX

    async def reads():
        async with client(app) as browser:
            await login(browser)
            base = {"grain": "month", "period": "fiscal_year"}
            return [
                await browser.get(PATH, params=base | {"project_id": str(px.id)}),
                await browser.get(PATH, params=base | {"unit_id": str(uuid4())}),
            ]

    assert [r.status_code for r in asyncio.run(reads())] == [404, 404]
