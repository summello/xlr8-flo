from __future__ import annotations

import asyncio
import logging
import urllib.parse
from collections.abc import Iterator, Mapping
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi import FastAPI

from flo.api import internal
from flo.api.health import app
from flo.api.internal import (
    QUOTA_POLICIES,
    GoogleCloudUsage,
    QuotaCollector,
    TickComponentSummary,
    TickReport,
    collect_quota_readings,
    get_internal_settings,
    get_quota_collectors,
    get_tick_processor,
)
from flo.api.origin_auth import ORIGIN_SECRET_HEADER, get_origin_settings
from flo.kernel.config import Settings
from flo.kernel.errors import install_problem_details
from flo.modules.ops import quota
from flo.modules.ops.graduation import GRADUATION_TRIGGERS
from flo.modules.ops.service import uploads_paused

_TEST_ORIGIN_SECRET = "test-origin-shared-secret-at-least-32-bytes"


@pytest.fixture(autouse=True)
def clear_dependency_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


def _collectors(values: Mapping[str, int]) -> dict[str, QuotaCollector]:
    collectors: dict[str, QuotaCollector] = {}
    for metric in QUOTA_POLICIES:
        current = values.get(metric, 0)

        async def collect(value: int = current) -> int:
            return value

        collectors[metric] = collect
    return collectors


def _get_quota(collectors: Mapping[str, QuotaCollector], database_url: str) -> httpx.Response:
    async def request() -> httpx.Response:
        app.dependency_overrides[get_quota_collectors] = lambda: collectors
        app.dependency_overrides[get_origin_settings] = lambda: Settings(
            origin_shared_secret=_TEST_ORIGIN_SECRET
        )
        app.dependency_overrides[get_internal_settings] = lambda: Settings(
            database_url=database_url
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={ORIGIN_SECRET_HEADER: _TEST_ORIGIN_SECRET},
        ) as client:
            return await client.get("/internal/health/quota")

    return asyncio.run(request())


def test_quota_endpoint_reports_every_required_metric_with_current_percentages(
    migrated_database: str,
) -> None:
    values = {
        "neon_storage": 256_000_000,
        "cloud_run_requests": 500_000,
        "r2_storage": 1_000_000_000,
        "artifact_registry": 100_000_000,
        "email_sends": 25,
        "neon_compute": 36_000,
    }

    response = _get_quota(_collectors(values), migrated_database)

    assert response.status_code == 200
    document = response.json()
    assert set(document["metrics"]) == {
        "neon_storage",
        "cloud_run_requests",
        "r2_storage",
        "artifact_registry",
        "email_sends",
        "neon_compute",
        "cloud_run_vcpu_seconds",
        "cloud_run_memory_gib_seconds",
        "email_sends_month",
        "log_ingest_bytes",
        "paying_customers",
        "monthly_active_users",
    }
    assert {
        name: (metric["current"], metric["percentage"])
        for name, metric in document["metrics"].items()
    } == {
        "neon_storage": (256_000_000, 50.0),
        "cloud_run_requests": (500_000, 25.0),
        "r2_storage": (1_000_000_000, 10.0),
        "artifact_registry": (100_000_000, 20.0),
        "email_sends": (25, 25.0),
        "neon_compute": (36_000, 10.0),
        "cloud_run_vcpu_seconds": (0, 0.0),
        "cloud_run_memory_gib_seconds": (0, 0.0),
        "email_sends_month": (0, 0.0),
        "log_ingest_bytes": (0, 0.0),
        "paying_customers": (0, 0.0),
        "monthly_active_users": (0, 0.0),
    }
    # 256 MB is 64% of the 400 MB trigger (50% of the cap): the steps follow the trigger
    assert [(a["metric"], a["threshold_percent"]) for a in document["alerts"]] == [
        ("neon_storage", 60)
    ]


def test_quota_authentication_rejects_before_opening_a_database_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_connections = 0

    class FakeCursor:
        async def fetchone(self) -> tuple[int]:
            return (256_000_000,)

    class FakeConnection:
        async def execute(self, *_: object) -> FakeCursor:
            return FakeCursor()

        async def close(self) -> None:
            return None

    async def connect(_: str) -> FakeConnection:
        nonlocal database_connections
        database_connections += 1
        return FakeConnection()

    def connect_sync(_: str) -> nullcontext[None]:
        nonlocal database_connections
        database_connections += 1
        return nullcontext()

    class FakeGoogleUsage:
        def cloud_run_requests_this_month(self) -> int:
            return 500_000

        def artifact_registry_bytes(self) -> int:
            return 100_000_000

        def cloud_run_vcpu_seconds_this_month(self) -> int:
            return 1

        def cloud_run_memory_gib_seconds_this_month(self) -> int:
            return 1

        def log_ingest_bytes_this_month(self) -> int:
            return 1

    class FakeStorage:
        def usage_bytes(self) -> int:
            return 1_000_000_000

    settings = Settings(
        database_url="postgresql://unused",
        gcp_project="flo-test-project",
        origin_shared_secret=_TEST_ORIGIN_SECRET,
    )
    quota_app = FastAPI()
    quota_app.include_router(internal.router)
    install_problem_details(quota_app)
    quota_app.dependency_overrides[get_origin_settings] = lambda: settings
    quota_app.dependency_overrides[get_internal_settings] = lambda: settings
    monkeypatch.setattr(internal.psycopg.AsyncConnection, "connect", connect)
    monkeypatch.setattr(internal.psycopg, "connect", connect_sync)
    monkeypatch.setattr(internal, "paying_customers", lambda _: 1)
    monkeypatch.setattr(internal, "mau_report", lambda _, now: SimpleNamespace(total=1))
    monkeypatch.setattr(internal, "GoogleCloudUsage", lambda _: FakeGoogleUsage())
    monkeypatch.setattr(internal, "create_storage", lambda _: FakeStorage())

    def record(_: Settings, readings: list[quota.Reading]) -> dict[str, quota.State]:
        return {r.metric: quota.State(r.current, 0, None, None, False, r.error) for r in readings}

    monkeypatch.setattr(internal, "_record_quota", record)

    async def request_all_three_outcomes() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=quota_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            missing = await client.get("/internal/health/quota")
            wrong = await client.get(
                "/internal/health/quota",
                headers={ORIGIN_SECRET_HEADER: "wrong-origin-secret"},
            )
            assert database_connections == 0
            correct = await client.get(
                "/internal/health/quota",
                headers={ORIGIN_SECRET_HEADER: _TEST_ORIGIN_SECRET},
            )
            return missing, wrong, correct

    missing, wrong, correct = asyncio.run(request_all_three_outcomes())

    assert missing.status_code == 404
    assert wrong.status_code == 404
    assert correct.status_code == 200
    assert database_connections == 5  # Neon size, two email counts, customers and MAU


@pytest.mark.parametrize(
    ("metric", "threshold", "action", "cost"),
    (
        (
            "neon_storage",
            60,
            "Archive audit partitions to R2 first; then Neon Launch",
            "$19/mo",
        ),
        (
            "cloud_run_requests",
            80,
            "Still free; set min-instances=1 for latency",
            "~$8–15/mo",
        ),
        ("r2_storage", 90, "Pay-as-you-go", "~$0.15/mo per 10 GB"),
        (
            "artifact_registry",
            80,
            "Prune to 3 images (automate first)",
            "~$0",
        ),
        (
            "email_sends",
            80,
            "Transactional sends continue and digests wait; move to Resend's paid tier",
            "$20/mo",
        ),
        ("neon_compute", 90, "Neon Launch", "included"),
    ),
)
def test_threshold_fixture_emits_the_pre_agreed_action_and_cost(
    metric: str,
    threshold: int,
    action: str,
    cost: str,
    caplog: pytest.LogCaptureFixture,
    migrated_database: str,
) -> None:
    current = QUOTA_POLICIES[metric].trigger * threshold // 100

    with caplog.at_level(logging.ERROR, logger="flo.modules.ops.quota"):
        report = asyncio.run(
            internal.quota_health(
                _collectors({metric: current}), Settings(database_url=migrated_database)
            )
        )

    assert isinstance(report, internal.QuotaReport)
    assert len(report.alerts) == 1
    assert report.alerts[0].model_dump() == {
        "metric": metric,
        "threshold_percent": threshold,
        "action": action,
        "cost": cost,
        "runbook": "docs/ops/free-tier-headroom.md",
    }
    assert f"metric={metric}" in caplog.text
    assert f"step={threshold}" in caplog.text
    assert f"action={action}" in caplog.text
    assert f"cost={cost}" in caplog.text


def test_quota_contract_fails_as_missing_when_a_metric_mapping_is_deleted() -> None:
    collectors = _collectors({})
    del collectors["r2_storage"]

    with pytest.raises(RuntimeError, match="MISSING quota collectors: r2_storage"):
        asyncio.run(collect_quota_readings(collectors))


def test_quota_failure_discloses_no_secret_in_body_or_logs(
    caplog: pytest.LogCaptureFixture,
    migrated_database: str,
) -> None:
    secret = "postgresql://flo:private@internal.example/flo"
    collectors = _collectors({})

    async def fail() -> int:
        raise RuntimeError(secret)

    collectors["neon_storage"] = fail
    with caplog.at_level(logging.ERROR):
        response = _get_quota(collectors, migrated_database)

    assert response.status_code == 503
    assert response.json()["metrics"]["neon_storage"]["error"] == "collector_failed"
    assert secret not in response.text
    assert "private" not in response.text
    assert secret not in caplog.text
    assert "private" not in caplog.text
    assert "quota collection failed metric=neon_storage" in caplog.text


def test_google_usage_reads_all_monitoring_and_registry_pages_without_credentials_in_urls() -> None:
    calls: list[tuple[str, str, float]] = []

    def request_json(url: str, token: str, timeout: float) -> dict[str, object]:
        calls.append((url, token, timeout))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        page_token = query.get("pageToken", [None])[0]
        if urllib.parse.urlsplit(url).hostname == "monitoring.googleapis.com":
            if page_token is None:
                return {
                    "timeSeries": [{"points": [{"value": {"int64Value": "17"}}]}],
                    "nextPageToken": "monitoring-next",
                }
            assert page_token == "monitoring-next"
            return {"timeSeries": [{"points": [{"value": {"int64Value": "5"}}]}]}
        if page_token is None:
            return {
                "dockerImages": [{"imageSizeBytes": "120"}],
                "nextPageToken": "registry-next",
            }
        assert page_token == "registry-next"
        return {"dockerImages": [{"imageSizeBytes": "30"}]}

    usage = GoogleCloudUsage(
        Settings(gcp_project="flo-test-project"),
        request_json=request_json,
        token_provider=lambda _: "metadata-access-token",
    )

    assert usage.cloud_run_requests_this_month(datetime(2026, 8, 25, tzinfo=UTC)) == 22
    assert usage.artifact_registry_bytes() == 150
    assert len(calls) == 4
    assert all(token == "metadata-access-token" for _, token, _ in calls)
    assert all("metadata-access-token" not in url for url, _, _ in calls)
    assert all(timeout == 5.0 for _, _, timeout in calls)


def test_jobs_tick_rejects_unauthenticated_calls_before_building_worker() -> None:
    settings = Settings(origin_shared_secret=_TEST_ORIGIN_SECRET)
    tick_app = FastAPI()
    tick_app.include_router(internal.router)
    install_problem_details(tick_app)
    tick_app.dependency_overrides[get_origin_settings] = lambda: settings
    built = 0

    def processor_factory() -> internal.TickProcessor:
        nonlocal built
        built += 1

        async def process() -> TickReport:
            return TickReport(
                jobs=TickComponentSummary(claimed=0, done=0, retried=0, dead=0),
                outbox=TickComponentSummary(claimed=0, done=0, retried=0, dead=0),
            )

        return process

    tick_app.dependency_overrides[get_tick_processor] = processor_factory

    async def request() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=tick_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            missing = await client.post("/internal/jobs/tick")
            wrong = await client.post(
                "/internal/jobs/tick",
                headers={ORIGIN_SECRET_HEADER: "wrong-origin-secret"},
            )
            assert built == 0
            accepted = await client.post(
                "/internal/jobs/tick",
                headers={ORIGIN_SECRET_HEADER: _TEST_ORIGIN_SECRET},
            )
            return missing, wrong, accepted

    missing, wrong, accepted = asyncio.run(request())

    assert missing.status_code == 404
    assert wrong.status_code == 404
    assert accepted.status_code == 200
    assert accepted.json() == {
        "jobs": {"claimed": 0, "done": 0, "retried": 0, "dead": 0},
        "outbox": {"claimed": 0, "done": 0, "retried": 0, "dead": 0},
    }
    assert built == 1


def test_cron_worker_request_shape_reaches_the_tick_handler_through_the_production_stack() -> None:
    """The private-app test above never exercises CSRF or idempotency; this one does.

    The shape below is exactly what infra/cron-worker/jobs-tick.ts sends, pinned on the
    TypeScript side by apps/web/src/api-proxy.test.ts. Before this test existed the cron
    request got a CSRF 403 (and, past that, a 400 for the missing Idempotency-Key) in
    production while every test stayed green.
    """

    built = 0

    def processor_factory() -> internal.TickProcessor:
        nonlocal built
        built += 1

        async def process() -> TickReport:
            return TickReport(
                jobs=TickComponentSummary(claimed=0, done=0, retried=0, dead=0),
                outbox=TickComponentSummary(claimed=0, done=0, retried=0, dead=0),
            )

        return process

    app.dependency_overrides[get_origin_settings] = lambda: Settings(
        origin_shared_secret=_TEST_ORIGIN_SECRET
    )
    app.dependency_overrides[get_tick_processor] = processor_factory
    pair = "cron-csrf-pair-0123456789abcdef"
    cron = {
        ORIGIN_SECRET_HEADER: _TEST_ORIGIN_SECRET,
        "Idempotency-Key": "cron-tick-1",
        "Cookie": f"flo_csrf={pair}",
        "X-CSRF-Token": pair,
    }

    async def request() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            accepted = await client.post("/internal/jobs/tick", headers=cron)
            without_pair = await client.post(
                "/internal/jobs/tick",
                headers={k: v for k, v in cron.items() if k not in {"Cookie", "X-CSRF-Token"}},
            )
            without_key = await client.post(
                "/internal/jobs/tick",
                headers={k: v for k, v in cron.items() if k != "Idempotency-Key"},
            )
            return accepted, without_pair, without_key

    accepted, without_pair, without_key = asyncio.run(request())

    assert accepted.status_code == 200, accepted.text
    assert built == 1
    # Removing either half of the contract fails closed instead of silently skipping jobs.
    assert without_pair.status_code == 403
    assert without_key.status_code == 400


def test_jobs_tick_is_absent_from_public_openapi_even_when_router_is_mounted() -> None:
    documented_app = FastAPI()
    documented_app.include_router(internal.router)

    assert "/internal/jobs/tick" not in documented_app.openapi()["paths"]


# E19-S10, OPS-001: the four further section 2.2 limits

NEW_METRICS = (
    "cloud_run_vcpu_seconds",
    "cloud_run_memory_gib_seconds",
    "email_sends_month",
    "log_ingest_bytes",
)


def _monitoring(
    *pages: list[dict[str, object]],
) -> tuple[GoogleCloudUsage, list[dict[str, list[str]]]]:
    queries: list[dict[str, list[str]]] = []

    def request_json(url: str, token: str, timeout: float) -> dict[str, object]:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        queries.append(query)
        index = int(query.get("pageToken", ["0"])[0])
        page: dict[str, object] = {"timeSeries": [{"points": [{"value": v} for v in pages[index]]}]}
        if index + 1 < len(pages):
            page["nextPageToken"] = str(index + 1)
        return page

    usage = GoogleCloudUsage(
        Settings(gcp_project="flo-test-project", cloud_run_service="flo-api"),
        request_json=request_json,
        token_provider=lambda _: "token",
    )
    return usage, queries


@pytest.mark.parametrize(
    "method",
    ["cloud_run_vcpu_seconds_this_month", "cloud_run_memory_gib_seconds_this_month"],
)
def test_allocation_time_is_the_floored_sum_of_every_page(method: str) -> None:
    usage, queries = _monitoring(
        [{"doubleValue": 10.6}, {"doubleValue": 0.6}], [{"doubleValue": 2.5}, {"int64Value": "3"}]
    )

    assert getattr(usage, method)() == 16
    assert len(queries) == 2
    empty, _ = _monitoring([])
    assert getattr(empty, method)() == 0


def test_allocation_time_sum_does_not_lose_a_unit_to_float_rounding() -> None:
    usage, _ = _monitoring([{"doubleValue": 0.1}] * 10)

    assert usage.cloud_run_vcpu_seconds_this_month() == 1


def test_no_log_series_is_a_failed_reading_not_zero() -> None:
    usage, _ = _monitoring([])

    async def logs() -> int:
        return usage.log_ingest_bytes_this_month()

    collectors = _collectors({}) | {"log_ingest_bytes": logs}
    readings = asyncio.run(collect_quota_readings(collectors))

    assert [(r.metric, r.current, r.error) for r in readings if r.error] == [
        ("log_ingest_bytes", None, "collector_failed")
    ]


def test_month_queries_start_on_the_first_and_only_cloud_run_names_the_service() -> None:
    now = datetime(2026, 12, 13, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    usage, queries = _monitoring([{"int64Value": "4"}])

    usage.cloud_run_vcpu_seconds_this_month(now)
    usage.cloud_run_memory_gib_seconds_this_month(now)
    assert usage.log_ingest_bytes_this_month(now) == 4

    cpu, memory, logs = (query["filter"][0] for query in queries)
    assert 'metric.type="run.googleapis.com/container/cpu/allocation_time"' in cpu
    assert 'metric.type="run.googleapis.com/container/memory/allocation_time"' in memory
    assert all('resource.labels.service_name="flo-api"' in f for f in (cpu, memory))
    assert logs == 'metric.type="logging.googleapis.com/billing/bytes_ingested"'
    assert {query["interval.startTime"][0] for query in queries} == {"2026-12-01T00:00:00Z"}
    assert {query["interval.endTime"][0] for query in queries} == {"2026-12-13T10:00:00Z"}


@pytest.mark.parametrize("bad", [{"doubleValue": "NaN"}, {"doubleValue": -1.0}, {}])
def test_a_bad_allocation_shape_fails_that_metric_only(bad: dict[str, object]) -> None:
    usage, _ = _monitoring([bad])

    async def vcpu() -> int:
        return usage.cloud_run_vcpu_seconds_this_month()

    collectors = _collectors({}) | {"cloud_run_vcpu_seconds": vcpu}
    readings = asyncio.run(collect_quota_readings(collectors))

    assert {r.metric: r.error for r in readings if r.error} == {
        "cloud_run_vcpu_seconds": "collector_failed"
    }


def test_month_email_count_takes_every_scope_and_leaves_out_last_month(
    migrated_database: str,
) -> None:
    now = datetime(2026, 12, 13, tzinfo=UTC)
    with psycopg.connect(migrated_database) as connection:
        identity = connection.execute(
            "INSERT INTO identity (id, email, password_hash) "
            "VALUES (%s, %s, '$argon2id$test-placeholder') RETURNING id",
            (uuid4(), f"{uuid4().hex}@example.test"),
        ).fetchone()
        assert identity is not None
        for org_id, identity_id, sent_at in (
            (uuid4(), None, "2026-12-01 00:00:00+00"),
            (None, identity[0], "2026-12-05 00:00:00+00"),
            (uuid4(), None, "2026-11-30 23:59:59+00"),
        ):
            connection.execute(
                "SELECT set_config('app.org_id', %s, true)", (str(org_id or UUID(int=0)),)
            )
            connection.execute(
                "INSERT INTO outbox (id, org_id, identity_id, topic, payload, idempotency_key, "
                "state, provider_message_id, sent_at, correlation_id, expires_at) "
                "VALUES (%s, %s, %s, 'email', '{}', %s, 'sent', 'm', %s, 'c', %s)",
                (
                    uuid4(),
                    org_id,
                    identity_id,
                    uuid4().hex,
                    sent_at,
                    None if identity_id is None else datetime.now(UTC) + timedelta(days=1),
                ),
            )
    settings = Settings(database_url=migrated_database)

    assert asyncio.run(internal._email_sends_month(settings, now)) == 2


@pytest.mark.parametrize("metric", NEW_METRICS)
@pytest.mark.parametrize("percent", [60, 80, 90, 100])
def test_new_limits_alert_at_their_share_and_pause_no_upload(
    metric: str,
    percent: int,
    caplog: pytest.LogCaptureFixture,
    migrated_database: str,
) -> None:
    current = QUOTA_POLICIES[metric].limit * percent // 100

    with caplog.at_level(logging.ERROR, logger="flo.modules.ops.quota"):
        report = asyncio.run(
            internal.quota_health(
                _collectors({metric: current}), Settings(database_url=migrated_database)
            )
        )

    assert isinstance(report, internal.QuotaReport)
    assert [(a.metric, a.threshold_percent) for a in report.alerts] == [(metric, percent)]
    assert caplog.text.count("quota.alert ") == 1
    with psycopg.connect(migrated_database) as connection:
        assert not uploads_paused(connection)


def test_new_limits_are_not_graduation_triggers() -> None:
    assert len(GRADUATION_TRIGGERS) == 9
    assert not {trigger.metric for trigger in GRADUATION_TRIGGERS} & set(NEW_METRICS)
    assert len(QUOTA_POLICIES) == 12


def test_the_headroom_doc_covers_every_section_2_2_row() -> None:
    root = Path(__file__).parents[3]

    def concerns(path: str, heading: str) -> dict[str, list[str]]:
        section = (root / path).read_text().split(heading, 1)[1]
        section = section.split("\n## ")[0].split("\n### ")[0]
        rows = [line.split("|")[1:-1] for line in section.splitlines() if line.startswith("|")]
        return {cells[0].strip(): [c.strip() for c in cells[1:]] for cells in rows[2:]}

    plan = concerns("docs/claude-plan.md", "### 2.2 Components")
    doc = concerns(
        "docs/ops/free-tier-headroom.md", "## Coverage of `docs/claude-plan.md` section 2.2"
    )

    assert set(doc) == set(plan)
    assert all(measured or reason for measured, reason in doc.values())
    named = {m.strip("` ") for measured, _ in doc.values() for m in measured.split(",") if m}
    # the headline graduation triggers are not section 2.2 headroom rows (E18-S11)
    assert named == set(QUOTA_POLICIES) - {"paying_customers", "monthly_active_users"}
