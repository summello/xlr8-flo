"""PERF-006 seed and PERF-001/2/3 measure harness (apps/api/perf): guards, verdicts, a short run."""

from __future__ import annotations

import argparse
import asyncio
import base64
import random

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from flo.kernel.config import Settings
from perf import measure, seed

KEY = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()  # a disposable test key
EVERY_ENDPOINT = {
    "GET project",
    "GET requisition",
    "GET purchase order",
    "GET vendor",
    "GET project balance",
    "GET projects",
    "GET requisitions",
    "GET purchase orders",
    "GET vendors",
    "GET project ledger",
    "GET search",
    "GET kpi definitions",
    "GET kpi value",
    "GET time series",
    "GET breakdown",
    "GET drill",
    "GET dimensions",
    "POST requisition submit",
    "POST approval decision",
}


def url_of(conninfo: str) -> str:
    params = conninfo_to_dict(conninfo)
    return (
        f"postgresql://{params['user']}:{params['password']}"
        f"@{params['host']}:{params.get('port', 5432)}/{params['dbname']}"
    )


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "postgresql://u:p@ep-x-pooler.eu-central-1.aws.neon.tech/db",
        "postgresql://u:p@203.0.113.7:5432/db",
        # libpq lets a query parameter override the authority
        "postgresql://u:p@localhost/db?host=db.example.com",
        "postgresql://u:p@localhost/db?hostaddr=203.0.113.7",
    ],
)
def test_the_seed_refuses_a_database_that_is_not_local(url, monkeypatch, capsys):
    assert seed.refuse_reason(url) is not None
    # The refusal comes before Settings and before any connection is opened.
    assert seed.main(["--scale", "0.01"], env={"DATABASE_URL": url} if url else {}) == 2
    assert capsys.readouterr().err.startswith("refused:")
    remote = Settings(database_url="postgresql://u:p@db.example.com:5432/db")
    with pytest.raises(seed.RefusedHost):
        seed.seed(None, remote)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "url", ["postgresql://u:p@localhost/db", "postgresql://u:p@127.0.0.1:5432/db"]
)
def test_a_local_database_passes_the_guard(url):
    assert seed.refuse_reason(url) is None


@pytest.mark.parametrize(
    ("group", "budget"), [("ordinary", 0.5), ("grid", 2.0), ("dashboard", 3.0)]
)
def test_a_group_exactly_at_budget_passes_and_one_microsecond_over_fails(group, budget):
    assert measure.verdict(group, budget) == "PASS"
    assert measure.verdict(group, budget + 1e-6) == "FAIL"
    assert measure.verdict(group, 0.0) == "PASS"


def test_the_group_verdict_is_taken_on_the_pooled_p95_not_the_mean():
    fast = [0.01] * 95
    slow = [0.6] * 5  # exactly 5 % slow: the p95 is still a fast one
    _, groups = measure.summarize({("ordinary", "a"): fast + slow})
    assert groups["ordinary"]["verdict"] == "PASS"
    _, groups = measure.summarize({("ordinary", "a"): fast[:-1] + slow + [0.6]})
    assert groups["ordinary"]["verdict"] == "FAIL"


def test_percentile_is_nearest_rank():
    assert measure.percentile([5, 1, 3, 2, 4], 0.5) == 3
    assert measure.percentile([5, 1, 3, 2, 4], 0.95) == 5
    assert measure.percentile([7], 0.95) == 7


def test_a_request_that_errors_is_recorded_and_makes_the_run_exit_non_zero():
    async def boom(_user: object) -> object:
        raise measure.MeasureError("GET /x: 500")

    async def fine(_user: object) -> object:
        return None

    outcome = measure.Outcome()
    items = [measure.Item("ordinary", "bad", boom), measure.Item("ordinary", "good", fine)]
    asyncio.run(measure.drive([object()], items, 0, outcome))  # type: ignore[list-item]
    assert outcome.errors == ["bad: GET /x: 500"]
    assert list(outcome.results) == [("ordinary", "good")]  # an error is never a timing
    assert measure.exit_code(len(outcome.errors)) == 1
    assert measure.exit_code(0) == 0


def test_the_plan_names_every_endpoint_and_scales_with_the_request_count():
    world = measure.World(["p"], ["r"], ["o"], ["v"], ["k"], ["g"], [("s", '"1"')], [("t", 1)])
    items = measure.plan(world, 100, random.Random(1))
    assert {i.name for i in items} == EVERY_ENDPOINT
    assert len(items) == 60 + 25 + 10 + 2  # the writes are the pre-made items, not a share
    assert measure.plan(world, 1, random.Random(1))  # a tiny run still names every endpoint


def test_seed_balances_reconcile_and_a_short_run_measures_every_endpoint(
    migrated_database, monkeypatch
):
    url = url_of(migrated_database)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", KEY)
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    settings = Settings(
        database_url=url,
        mfa_encryption_key=KEY,
        identity_argon2_time_cost=1,
        identity_argon2_memory_cost_kib=8192,
        identity_argon2_parallelism=1,
    )
    with psycopg.connect(url, autocommit=True) as conn:
        seed.seed(conn, settings, scale=0.01, users=3)
        assert conn.execute("SELECT count(*) FROM organization").fetchone() == (seed.ORGS,)
        # The large organization holds half of every volume (the worst case measured).
        big, rest = conn.execute(
            "SELECT count(*) FILTER (WHERE o.code = 'PERF0'), "
            "count(*) FILTER (WHERE o.code <> 'PERF0') FROM project p "
            "JOIN organization_code o ON o.org_id = p.org_id"
        ).fetchone() or (0, 0)
        assert big >= rest / 2 > 0
        assert conn.execute(
            "SELECT count(*) FROM mfa_factor WHERE secret_ciphertext IS NOT NULL"
        ).fetchone() == (3,)
        # Plant: one balance off by one cent (rolled back). The consistency check must name it.
        with conn.transaction(force_rollback=True):
            conn.execute(
                "UPDATE project_balance SET actual = actual + 0.01 "
                "WHERE project_id = (SELECT project_id FROM project_balance LIMIT 1)"
            )
            with pytest.raises(AssertionError, match="differ from the ledger"):
                seed._assert_consistent(conn)
        seed._assert_consistent(conn)

    # E30-S13 P6: the server the run starts is bound by row-level security, as production is.
    measure.restrict(url)
    options = measure.server_env("o" * 40, 1)["PGOPTIONS"]
    with psycopg.connect(url, options=options) as timed:
        assert timed.execute(
            "SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone() == ("flo_test_api", False, False)
        assert timed.execute("SHOW is_superuser").fetchone() == ("off",)
    remote = "postgresql://u:p@db.example.com:5432/db"
    with pytest.raises(seed.RefusedHost):
        measure.restrict(remote)
    with monkeypatch.context() as patch, pytest.raises(seed.RefusedHost):
        patch.setenv("TEST_DATABASE_URL", remote)
        measure.restrict(url)

    # The dashboard is only measured on current summaries: a stale status refuses the run.
    with monkeypatch.context() as patch:
        patch.setattr(measure, "summary_status", lambda *_: argparse.Namespace(status="stale"))
        with pytest.raises(measure.MeasureError, match="not current"):
            measure.refresh_summaries(settings)

    # A failed timed job must fail the run: the import raises, the export is fine.
    async def failing_import(_user: object, _rows: int) -> float:
        raise measure.MeasureError("422 bad template")

    async def fine_export(_user: object) -> float:
        return 1.0

    monkeypatch.setattr(measure, "storage_reachable", lambda _settings: True)
    monkeypatch.setattr(measure, "timed_import", failing_import)
    monkeypatch.setattr(measure, "timed_export", fine_export)
    args = argparse.Namespace(
        requests=60, warmup=5, think=0.0, users=3, skip_jobs=False, import_rows=5
    )
    result = asyncio.run(measure.run(args, settings, "o" * 40))
    assert result["errors"] == ["import job: 422 bad template"]
    assert result["jobs"]["import"].startswith("failed:") and result["jobs"]["export"] == 1.0
    assert measure.exit_code(len(result["errors"])) == 1
    assert {e["endpoint"] for e in result["endpoints"]} == EVERY_ENDPOINT
    assert set(result["groups"]) == set(measure.BUDGETS)
    assert all(e["n"] >= 1 and e["p95"] > 0 for e in result["endpoints"])
