"""E19-S06, OPS-001: the ladder, the persisted reading and one alert per crossing, on Postgres."""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

import psycopg
import pytest

from flo.api import internal
from flo.api.internal import QUOTA_POLICIES, get_quota_collectors
from flo.kernel.config import Settings
from flo.kernel.migrate import apply_migrations, discover_migrations
from flo.modules.ops import quota
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.test_internal import (  # the fixture is autouse: _get_quota overrides health.app
    _collectors,
    _get_quota,
    clear_dependency_overrides,  # noqa: F401
)

LOGGER = "flo.modules.ops.quota"
SECRET = "postgresql://flo:private@internal.example/flo"


def reading(metric="neon_storage", current=0, error=None):
    policy = QUOTA_POLICIES[metric]
    return quota.Reading(
        metric,
        current,
        policy.trigger,
        policy.limit,
        policy.unit,
        policy.action,
        policy.cost,
        error,
    )


def run(url, current, metric="neon_storage", error=None):
    with psycopg.connect(url, autocommit=True) as connection:
        return quota.record(connection, reading(metric, current, error))


def rows(url, columns="metric"):
    with psycopg.connect(url) as connection:
        return connection.execute(
            f"SELECT {columns} FROM platform_quota_state ORDER BY metric"
        ).fetchall()


def at(metric, percent):
    return QUOTA_POLICIES[metric].trigger * percent // 100


def alerts(caplog):
    return [r for r in caplog.records if r.getMessage().startswith("quota.alert ")]


@pytest.mark.parametrize("metric", sorted(QUOTA_POLICIES))
def test_ladder_is_measured_against_the_trigger_and_counts_the_line(metric):
    trigger = QUOTA_POLICIES[metric].trigger
    assert QUOTA_POLICIES[metric].thresholds == (60, 80, 90)
    for percent, step in (
        (59, 0),
        (60, 60),
        (79, 60),
        (80, 80),
        (89, 80),
        (90, 90),
        (99, 90),
        (100, 100),
        (140, 100),
    ):
        assert quota.step_for(at(metric, percent), trigger) == step, percent
    assert quota.step_for(trigger * 60 // 100 - 1, trigger) == 0


def test_one_run_persists_every_metric_and_a_second_updates_the_same_rows(migrated_database):
    values = {name: at(name, 70) for name in QUOTA_POLICIES}
    for _ in range(2):
        response = _get_quota(_collectors(values), migrated_database)
        assert response.status_code == 200, response.text
    stored = rows(
        migrated_database,
        "metric, current, trigger_value, limit_value, share_percent, step, measured_at",
    )
    assert [row[0] for row in stored] == sorted(QUOTA_POLICIES)
    for metric, current, trigger, limit, share, step, measured_at in stored:
        policy = QUOTA_POLICIES[metric]
        assert (current, trigger, limit) == (values[metric], policy.trigger, policy.limit)
        assert share <= 70 and share > 69 and step == 60
        assert isinstance(measured_at, datetime)


def test_an_alert_is_written_once_per_upward_crossing(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    seen = []
    for percent in (80, 80, 90, 60, 80):
        run(migrated_database, at("neon_storage", percent))
        seen.append(len(alerts(caplog)))
    assert seen == [1, 1, 2, 2, 3]
    first = alerts(caplog)[0]
    assert first.levelno == logging.ERROR
    assert (first.metric, first.step, first.share_percent) == ("neon_storage", 80, "80")
    assert first.action == QUOTA_POLICIES["neon_storage"].action
    assert first.cost == QUOTA_POLICIES["neon_storage"].cost
    assert rows(migrated_database, "alerted_step, alerted_at IS NOT NULL") == [(80, True)]


def test_two_overlapping_runs_alert_once(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    run(migrated_database, 0)
    with psycopg.connect(migrated_database) as holder, ThreadPoolExecutor(2) as pool:
        holder.execute("SELECT 1 FROM platform_quota_state FOR UPDATE")
        futures = [pool.submit(run, migrated_database, at("neon_storage", 80)) for _ in range(2)]
        # both runs are inside record() and waiting on the row before it is released
        with psycopg.connect(migrated_database, autocommit=True) as watch:
            deadline = time.monotonic() + 10
            while watch.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone() != (2,):
                assert time.monotonic() < deadline, "the runs never reached the lock"
                time.sleep(0.02)
        holder.commit()
        for future in futures:
            future.result(timeout=10)
    assert len(alerts(caplog)) == 1


def test_a_rolled_back_run_logs_nothing_and_the_next_one_alerts(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    run(migrated_database, 0)
    with psycopg.connect(migrated_database, autocommit=True) as connection:
        # a deferred trigger fails the COMMIT itself, after every statement has succeeded
        connection.execute(
            "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'refused at commit'; END $$"
        )
        connection.execute(
            "CREATE CONSTRAINT TRIGGER refuse AFTER UPDATE ON platform_quota_state "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse()"
        )
    with pytest.raises(psycopg.errors.RaiseException):
        run(migrated_database, at("neon_storage", 80))
    assert not alerts(caplog)
    assert rows(migrated_database, "alerted_step") == [(0,)]
    with psycopg.connect(migrated_database, autocommit=True) as connection:
        connection.execute("DROP TRIGGER refuse ON platform_quota_state")
    run(migrated_database, at("neon_storage", 80))
    assert len(alerts(caplog)) == 1


def test_one_failing_collector_keeps_its_last_reading_and_hides_no_other(migrated_database, caplog):
    values = {name: at(name, 70) for name in QUOTA_POLICIES}
    assert _get_quota(_collectors(values), migrated_database).status_code == 200
    before = rows(migrated_database, "metric, current, step, measured_at")

    async def fail() -> int:
        raise RuntimeError(SECRET)

    raised = {name: at(name, 85) for name in QUOTA_POLICIES}
    collectors = _collectors(raised) | {"r2_storage": fail}
    caplog.clear()
    with caplog.at_level(logging.INFO):
        response = _get_quota(collectors, migrated_database)
    assert response.status_code == 503
    body = response.json()["metrics"]
    assert set(body) == set(QUOTA_POLICIES)
    assert body["r2_storage"]["error"] == "collector_failed"
    assert body["r2_storage"]["current"] == values["r2_storage"]
    assert body["neon_storage"]["step"] == 80 and body["neon_storage"]["error"] is None
    after = {row[0]: row for row in rows(migrated_database, "metric, current, step, measured_at")}
    assert after["r2_storage"] == next(row for row in before if row[0] == "r2_storage")
    assert after["neon_storage"][2] == 80
    assert {r.metric for r in alerts(caplog)} == set(QUOTA_POLICIES) - {"r2_storage"}
    assert "quota collection failed metric=r2_storage" in caplog.text
    stored = str(rows(migrated_database, "*"))
    for text in (response.text, caplog.text, stored):
        assert "private" not in text and "internal.example" not in text


def test_a_reading_three_ticks_old_is_reported_stale(migrated_database):
    run(migrated_database, at("neon_storage", 70))
    with psycopg.connect(migrated_database) as connection:
        connection.execute(
            "UPDATE platform_quota_state SET measured_at = now() - interval '46 minutes'"
        )
    state = run(migrated_database, None, error="collector_failed")
    assert state.stale and state.current == at("neon_storage", 70)


def test_unconfigured_neon_compute_is_not_measured_and_not_a_failure(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    settings = Settings(database_url=migrated_database)
    assert settings.neon_api_key is None
    collectors = _collectors({}) | {
        "neon_compute": internal.get_quota_collectors(settings)["neon_compute"]
    }
    response = _get_quota(collectors, migrated_database)
    assert response.status_code == 200, response.text
    assert response.json()["metrics"]["neon_compute"]["current"] is None
    assert response.json()["metrics"]["neon_compute"]["percentage"] is None
    stored = dict(
        (row[0], row[1:])
        for row in rows(migrated_database, "metric, current, step, error, measured_at")
    )
    assert stored["neon_compute"] == (None, 0, "not_configured", None)
    assert not alerts(caplog)


def neon_settings():
    return Settings(neon_project_id="p", neon_api_key="A" * 43)


def project_document(seconds):
    return {
        "project": {
            "id": "p",
            "compute_time_seconds": seconds,
            "consumption_period_start": "2026-12-01T00:00:00Z",
        }
    }


def test_neon_compute_reads_integer_seconds_from_the_project_document():
    calls = []

    def request_json(url, token, timeout):
        calls.append((url, token, timeout))
        return project_document(288000)

    seconds = internal._neon_compute_seconds(neon_settings(), request_json=request_json)
    assert seconds == 288000
    assert calls == [("https://console.neon.tech/api/v2/projects/p", "A" * 43, 5.0)]
    assert quota.step_for(seconds, QUOTA_POLICIES["neon_compute"].trigger) == 100


@pytest.mark.parametrize("bad", [-1, "private-provider-text", 1.5, True, None])
def test_neon_compute_rejects_a_bad_value_without_provider_text(bad):
    with pytest.raises(RuntimeError) as raised:
        internal._neon_compute_seconds(
            neon_settings(), request_json=lambda *_: project_document(bad)
        )
    assert "private" not in str(raised.value)


def test_the_migration_reverses_with_a_row_present(empty_database):
    revisions = discover_migrations(MIGRATIONS)
    mine = next(r for r in revisions if r.path.name.endswith("_platform_quota_state.py"))
    url = empty_database
    apply_migrations(revisions, url)
    run(url, 1)
    for _ in range(2):
        with psycopg.connect(url) as connection:
            mine.downgrade(connection)
            assert connection.execute("SELECT to_regclass('platform_quota_state')").fetchone() == (
                None,
            )
            mine.upgrade(connection)
    assert rows(url) == []


def test_the_route_answers_503_when_the_state_cannot_be_written():
    settings = Settings(database_url="postgresql://127.0.0.1:1/none")
    with pytest.raises(internal.ProblemError):
        asyncio.run(internal.quota_health(_collectors({}), settings))


def add_tenants(conn, first, last, *, billing="active", demo=False):
    for n in range(first, last):
        org = uuid4()
        conn.execute("INSERT INTO organization(id, name) VALUES (%s, 'T')", (org,))
        conn.execute(
            "INSERT INTO organization_code(code, org_id, display_name, billing_status, is_demo, "
            "billing_period_start, billing_period_end) "
            "VALUES (%s, %s, 'T', %s, %s, current_date, current_date)",
            (f"T{n}", org, billing, demo),
        )
    return org


def add_users(conn, org, count):
    for _ in range(count):
        user = uuid4()
        conn.execute(
            "INSERT INTO identity(id, email, password_hash) VALUES (%s, %s, '$argon2id$x')",
            (user, f"{user}@example.test"),
        )
        with conn.transaction():
            conn.execute("SELECT set_config('app.org_id', %s, true)", (str(org),))
            conn.execute(
                "INSERT INTO mau_day (org_id, identity_id, day) VALUES (%s, %s, current_date)",
                (org, user),
            )


def tick(url, metric, caplog):
    """One real collector run and record; the alert lines it wrote."""
    settings = Settings(database_url=url)
    collect = get_quota_collectors(settings)[metric]
    caplog.clear()
    run(url, asyncio.run(collect()), metric)
    return [(r.metric, r.step) for r in alerts(caplog)]


def test_paying_customers_alert_at_each_crossing(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    with psycopg.connect(migrated_database, autocommit=True) as conn:
        add_tenants(conn, 0, 5)
        add_tenants(conn, 20, 23, demo=True)
        add_tenants(conn, 30, 33, billing="past_due")
        assert tick(migrated_database, "paying_customers", caplog) == []
        add_tenants(conn, 5, 6)
        assert tick(migrated_database, "paying_customers", caplog) == [("paying_customers", 60)]
        assert tick(migrated_database, "paying_customers", caplog) == []
        add_tenants(conn, 6, 10)
        assert tick(migrated_database, "paying_customers", caplog) == [("paying_customers", 100)]


def test_monthly_active_users_alert_at_each_crossing(migrated_database, caplog):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    metric = "monthly_active_users"
    with psycopg.connect(migrated_database, autocommit=True) as conn:
        org = add_tenants(conn, 0, 1)
        add_users(conn, add_tenants(conn, 1, 2, demo=True), 5)
        add_users(conn, org, 119)
        assert tick(migrated_database, metric, caplog) == []
        add_users(conn, org, 1)
        assert tick(migrated_database, metric, caplog) == [(metric, 60)]
        assert tick(migrated_database, metric, caplog) == []
        add_users(conn, org, 80)
        assert tick(migrated_database, metric, caplog) == [(metric, 100)]
