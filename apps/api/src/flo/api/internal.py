"""Operational endpoints consumed by the authenticated cron worker."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Annotated, Literal, cast
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

from flo.api.authz_factory import production_authorization_resolver
from flo.api.origin_auth import require_origin_secret
from flo.kernel.adapters.malwarebazaar import create_hash_lookup
from flo.kernel.authz import PermissionResolverFactory, public_route
from flo.kernel.config import Settings
from flo.kernel.email import (
    DOMAIN_CHECK_JOB,
    create_domain_checker,
    create_email_sender,
    latest_domain_check,
    latest_domain_status,
    po_domain_gate,
)
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.jobs import Job, JobRunner, PermanentJobError
from flo.kernel.jobs.runner import RunnerConnection
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher, email_handler
from flo.kernel.outbox.dispatcher import DispatcherConnection
from flo.kernel.outbox.store import EMAIL_DAILY_CAP, EMAIL_SENDS_24H_SQL
from flo.kernel.ports.email import PermanentEmailError, TransientEmailError
from flo.kernel.storage import (
    PENDING_PURGE_JOB_KIND,
    create_storage,
    enqueue_pending_purge,
    pending_purge_handler,
)
from flo.kernel.tenancy.context import Scope
from flo.modules.approvals.reminders import job_handler as reminders_job_handler
from flo.modules.approvals.reminders import run_all as run_approval_reminders
from flo.modules.approvals.schemas import ReminderReport
from flo.modules.budget.reconcile import job_handler, reconcile_all
from flo.modules.collaboration import jobs as collaboration_jobs
from flo.modules.imports.jobs import handlers as import_handlers
from flo.modules.notifications import digest as notification_digest
from flo.modules.ops import monitors, quota, tenant_export
from flo.modules.ops.graduation import (
    CUSTOMER_TARGET,
    MAU_TARGET,
    NEON_COMPUTE_LIMIT_SECONDS,
    NEON_COMPUTE_TRIGGER_SECONDS,
    paying_customers,
)
from flo.modules.org import trial
from flo.modules.org.fx import MAX_BYTES, FeedFailure, Fetcher, ingest
from flo.modules.org.mau import mau_report
from flo.modules.org.schemas import FxIngestReport, MauReport
from flo.modules.reporting import service as reporting
from flo.modules.requisitions.service import expire_org
from flo.modules.sourcing import lifecycle as rfq_lifecycle
from flo.modules.support import service as support_service
from flo.modules.support.schemas import FeedbackReport
from flo.modules.vendors import expiry as vendor_expiry

_logger = logging.getLogger(__name__)
_METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
_DECIMAL_MB = 1_000_000
_DECIMAL_GB = 1_000_000_000

QuotaCollector = Callable[[], Awaitable[int]]
JsonObject = dict[str, object]
JsonRequester = Callable[[str, str, float], JsonObject]
TokenProvider = Callable[[float], str]
TickProcessor = Callable[[], Awaitable["TickReport"]]


QuotaUnit = Literal["bytes", "requests", "emails", "seconds", "gib_seconds", "customers", "users"]


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    label: str
    limit: int  # the free plan's cap
    trigger: int  # the graduation-plan figure the steps are measured against
    unit: QuotaUnit
    thresholds: tuple[int, ...]
    action: str
    cost: str


QUOTA_POLICIES: dict[str, QuotaPolicy] = {
    "neon_storage": QuotaPolicy(
        label="Neon storage",
        limit=512 * _DECIMAL_MB,
        trigger=400 * _DECIMAL_MB,
        unit="bytes",
        thresholds=(60, 80, 90),
        action="Archive audit partitions to R2 first; then Neon Launch",
        cost="$19/mo",
    ),
    "neon_compute": QuotaPolicy(
        label="Neon compute",
        limit=NEON_COMPUTE_LIMIT_SECONDS,
        trigger=NEON_COMPUTE_TRIGGER_SECONDS,
        unit="seconds",
        thresholds=(60, 80, 90),
        action="Neon Launch",
        cost="included",
    ),
    "cloud_run_requests": QuotaPolicy(
        label="Cloud Run requests",
        limit=2_000_000,
        trigger=1_600_000,
        unit="requests",
        thresholds=(60, 80, 90),
        action="Still free; set min-instances=1 for latency",
        cost="~$8–15/mo",
    ),
    "r2_storage": QuotaPolicy(
        label="R2 storage",
        limit=10 * _DECIMAL_GB,
        trigger=8 * _DECIMAL_GB,
        unit="bytes",
        thresholds=(60, 80, 90),
        action="Pay-as-you-go",
        cost="~$0.15/mo per 10 GB",
    ),
    "email_sends": QuotaPolicy(
        label="Email",
        limit=EMAIL_DAILY_CAP,  # the report uses settings.email_daily_cap
        trigger=80,
        unit="emails",
        thresholds=(60, 80, 90),
        action="Transactional sends continue and digests wait; move to Resend's paid tier",
        cost="$20/mo",
    ),
    "artifact_registry": QuotaPolicy(
        label="Artifact Registry",
        limit=_DECIMAL_GB // 2,
        trigger=4 * _DECIMAL_GB // 10,
        unit="bytes",
        thresholds=(60, 80, 90),
        action="Prune to 3 images (automate first)",
        cost="~$0",
    ),
    # E19-S10: not graduation triggers, so the steps are shares of the free-tier limit itself
    "cloud_run_vcpu_seconds": QuotaPolicy(
        label="Cloud Run vCPU",
        limit=180_000,
        trigger=180_000,
        unit="seconds",
        thresholds=(60, 80, 90),
        action="Still free; set min-instances=1 for latency",
        cost="~$8–15/mo",
    ),
    "cloud_run_memory_gib_seconds": QuotaPolicy(
        label="Cloud Run memory",
        limit=360_000,
        trigger=360_000,
        unit="gib_seconds",
        thresholds=(60, 80, 90),
        action="Still free; set min-instances=1 for latency",
        cost="~$8–15/mo",
    ),
    "email_sends_month": QuotaPolicy(
        label="Email (month)",
        limit=3_000,
        trigger=3_000,
        unit="emails",
        thresholds=(60, 80, 90),
        action="Move to Resend's paid tier",
        cost="$20/mo",
    ),
    "log_ingest_bytes": QuotaPolicy(
        label="Log ingest",
        limit=50 * 1024**3,
        trigger=50 * 1024**3,
        unit="bytes",
        thresholds=(60, 80, 90),
        action="Lower the log level or add an exclusion",
        cost="$0.50/GiB",
    ),
    # E18-S11: the plan's two headline graduation triggers, not free-tier headroom
    "paying_customers": QuotaPolicy(
        label="Paying customers",
        limit=CUSTOMER_TARGET,
        trigger=CUSTOMER_TARGET,
        unit="customers",
        thresholds=(60, 80, 90),
        action="Graduation trigger: review section 7 of docs/claude-plan.md",
        cost="see section 7",
    ),
    "monthly_active_users": QuotaPolicy(
        label="Monthly active users",
        limit=MAU_TARGET,
        trigger=MAU_TARGET,
        unit="users",
        thresholds=(60, 80, 90),
        action="Graduation trigger: review section 7 of docs/claude-plan.md",
        cost="see section 7",
    ),
}


class QuotaNotConfigured(Exception):
    """The collector has no credentials here: not measured, which is not a failure."""


class QuotaAlert(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    threshold_percent: int = Field(ge=1, le=100)
    action: str
    cost: str
    runbook: str


class QuotaMetric(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    current: int | None = Field(ge=0)
    limit: int = Field(gt=0)
    trigger: int = Field(gt=0)
    unit: QuotaUnit
    percentage: float | None = Field(ge=0)  # of the limit
    share_percent: float | None = Field(ge=0)  # of the trigger
    step: Literal[0, 60, 80, 90, 100]
    measured_at: datetime | None
    stale: bool
    error: str | None
    alert: QuotaAlert | None = None


class QuotaReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metrics: dict[str, QuotaMetric]
    alerts: tuple[QuotaAlert, ...]


class TickComponentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claimed: int = Field(ge=0)
    done: int = Field(ge=0)
    retried: int = Field(ge=0)
    dead: int = Field(ge=0)


class TickReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    jobs: TickComponentSummary
    outbox: TickComponentSummary


def _json_object(raw: bytes) -> JsonObject:
    value = json.loads(raw)
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise RuntimeError("provider returned an invalid JSON document")
    return cast(JsonObject, value)


def _metadata_token(timeout_seconds: float) -> str:
    request = urllib.request.Request(
        _METADATA_TOKEN_URL,
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        document = _json_object(response.read())
    token = document.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("metadata server returned no access token")
    return token


def _authorized_json(url: str, access_token: str, timeout_seconds: float) -> JsonObject:
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        return _json_object(response.read())


def _objects(value: object, field: str) -> list[Mapping[str, object]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise RuntimeError(f"provider returned an invalid {field} collection")
    return cast(list[Mapping[str, object]], value)


def _mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError(f"provider returned an invalid {field} object")
    return cast(Mapping[str, object], value)


def _month_start(now: datetime | None) -> tuple[datetime, datetime]:
    """00:00 UTC on the 1st, and now: the window of every monthly free-tier limit."""

    end = now or datetime.now(UTC)
    if end.tzinfo is None:
        raise ValueError("quota clock must be timezone-aware")
    end = end.astimezone(UTC)
    return end.replace(day=1, hour=0, minute=0, second=0, microsecond=0), end


def _int64(value: Mapping[str, object]) -> int:
    raw = value.get("int64Value")
    if not isinstance(raw, str) or not raw.isdecimal():
        raise RuntimeError("Cloud Monitoring returned an invalid count")
    return int(raw)


class GoogleCloudUsage:
    """Read Cloud Run, Cloud Logging and Artifact Registry usage with the runtime identity."""

    def __init__(
        self,
        settings: Settings,
        *,
        request_json: JsonRequester = _authorized_json,
        token_provider: TokenProvider = _metadata_token,
    ) -> None:
        if settings.gcp_project is None:
            raise RuntimeError("GCP_PROJECT is not configured")
        self._project = settings.gcp_project
        self._service = settings.cloud_run_service
        self._location = settings.artifact_registry_location
        self._repository = settings.artifact_registry_repository
        self._timeout_seconds = settings.quota_timeout_seconds
        self._request_json = request_json
        self._access_token = token_provider(self._timeout_seconds)

    def _pages(self, base_url: str, query: Mapping[str, str]) -> list[JsonObject]:
        pages: list[JsonObject] = []
        page_token: str | None = None
        while True:
            parameters = dict(query)
            if page_token is not None:
                parameters["pageToken"] = page_token
            url = f"{base_url}?{urllib.parse.urlencode(parameters)}"
            page = self._request_json(url, self._access_token, self._timeout_seconds)
            pages.append(page)
            raw_token = page.get("nextPageToken")
            if raw_token is None:
                return pages
            if not isinstance(raw_token, str) or not raw_token:
                raise RuntimeError("provider returned an invalid next-page token")
            page_token = raw_token

    def _month_points(
        self, metric_type: str, now: datetime | None, *, service: bool = True
    ) -> Iterator[Mapping[str, object]]:
        start, end = _month_start(now)
        base_url = (
            "https://monitoring.googleapis.com/v3/projects/"
            f"{urllib.parse.quote(self._project, safe='')}/timeSeries"
        )
        series_filter = f'metric.type="{metric_type}"'
        if service:
            series_filter += (
                ' AND resource.type="cloud_run_revision" '
                f'AND resource.labels.service_name="{self._service}"'
            )
        query = {
            "filter": series_filter,
            "interval.startTime": start.isoformat().replace("+00:00", "Z"),
            "interval.endTime": end.isoformat().replace("+00:00", "Z"),
            "view": "FULL",
            "pageSize": "100000",
        }
        for page in self._pages(base_url, query):
            for series in _objects(page.get("timeSeries"), "timeSeries"):
                for point in _objects(series.get("points"), "points"):
                    yield _mapping(point.get("value"), "point value")

    def cloud_run_requests_this_month(self, now: datetime | None = None) -> int:
        points = self._month_points("run.googleapis.com/request_count", now)
        return sum(_int64(value) for value in points)

    def _allocation_time(self, metric: str, now: datetime | None) -> int:
        points: list[float] = []
        for value in self._month_points(f"run.googleapis.com/container/{metric}", now):
            seconds = value.get("doubleValue")
            if seconds is None:
                points.append(_int64(value))
            elif isinstance(seconds, int | float) and math.isfinite(seconds) and seconds >= 0:
                points.append(seconds)
            else:
                raise RuntimeError("Cloud Monitoring returned an invalid allocation time")
        # fsum, not +=: ten 0.1 points must floor to 1, not to 0.999...
        return math.floor(math.fsum(points))

    def cloud_run_vcpu_seconds_this_month(self, now: datetime | None = None) -> int:
        return self._allocation_time("cpu/allocation_time", now)

    def cloud_run_memory_gib_seconds_this_month(self, now: datetime | None = None) -> int:
        return self._allocation_time("memory/allocation_time", now)

    def log_ingest_bytes_this_month(self, now: datetime | None = None) -> int:
        points = self._month_points(
            "logging.googleapis.com/billing/bytes_ingested", now, service=False
        )
        counts = [_int64(value) for value in points]
        if not counts:
            # a project always logs something: no series is a wrong name or filter, not zero
            raise RuntimeError("Cloud Monitoring returned no log ingest series")
        return sum(counts)

    def artifact_registry_bytes(self) -> int:
        base_url = (
            "https://artifactregistry.googleapis.com/v1/projects/"
            f"{urllib.parse.quote(self._project, safe='')}/locations/{self._location}/"
            f"repositories/{self._repository}/dockerImages"
        )
        total = 0
        for page in self._pages(base_url, {"pageSize": "1000"}):
            for image in _objects(page.get("dockerImages"), "dockerImages"):
                raw_size = image.get("imageSizeBytes")
                if not isinstance(raw_size, str) or not raw_size.isdecimal():
                    raise RuntimeError("Artifact Registry returned an invalid image size")
                total += int(raw_size)
        return total


async def _neon_storage_bytes(settings: Settings) -> int:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    connection = await psycopg.AsyncConnection.connect(settings.database_url.get_secret_value())
    try:
        cursor = await connection.execute("SELECT pg_database_size(current_database())")
        row = await cursor.fetchone()
    finally:
        await connection.close()
    if row is None or not isinstance(row[0], int) or row[0] < 0:
        raise RuntimeError("PostgreSQL returned an invalid database size")
    return row[0]


async def _count_emails(settings: Settings, query: str, params: tuple[object, ...]) -> int:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    connection = await psycopg.AsyncConnection.connect(settings.database_url.get_secret_value())
    try:
        # psycopg opens the transaction on the first statement and closing rolls it back; the
        # SET LOCALs are the worker marker of WorkerOutboxStore.claim. The cap is the platform
        # account's, so tenant and identity rows both count.
        await connection.execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
        await connection.execute("SET LOCAL app.worker = 'jobs'")
        cursor = await connection.execute(query, params)
        row = await cursor.fetchone()
    finally:
        await connection.close()
    if row is None or not isinstance(row[0], int) or row[0] < 0:
        raise RuntimeError("PostgreSQL returned an invalid email count")
    return row[0]


async def _email_sends_24h(settings: Settings) -> int:
    return await _count_emails(settings, EMAIL_SENDS_24H_SQL, ())


async def _email_sends_month(settings: Settings, now: datetime | None = None) -> int:
    start, _ = _month_start(now)
    return await _count_emails(
        settings,
        "SELECT (SELECT count(*) FROM outbox WHERE topic = 'email' AND sent_at >= %s) "
        # sent sign-up mail whose request was swept since
        "+ COALESCE((SELECT sent FROM email_sent_removed WHERE month = %s), 0)",
        (start, start.date()),
    )


async def _business_count(
    settings: Settings, read: Callable[[psycopg.Connection[tuple[object, ...]]], int]
) -> int:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    url = settings.database_url.get_secret_value()

    def run() -> int:
        with psycopg.connect(url) as connection:
            return read(connection)

    return await asyncio.to_thread(run)


def _neon_compute_seconds(
    settings: Settings, *, request_json: JsonRequester = _authorized_json
) -> int:
    """Compute time used in the current Neon billing period, from the project document."""

    if not settings.neon_project_id or not (
        settings.neon_api_key and settings.neon_api_key.get_secret_value()
    ):
        raise QuotaNotConfigured
    document = request_json(
        "https://console.neon.tech/api/v2/projects/"
        f"{urllib.parse.quote(settings.neon_project_id, safe='')}",
        settings.neon_api_key.get_secret_value(),
        settings.quota_timeout_seconds,
    )
    seconds = _mapping(document.get("project"), "project").get("compute_time_seconds")
    if type(seconds) is not int or seconds < 0:
        raise RuntimeError("Neon returned an invalid compute time")
    return seconds


def get_internal_settings() -> Settings:
    return Settings()


def get_quota_collectors(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> Mapping[str, QuotaCollector]:
    async def r2_storage_bytes() -> int:
        storage = create_storage(settings)
        return await asyncio.to_thread(storage.usage_bytes)

    # built inside each collector: a missing project or a failed token fetch hides only that one
    async def cloud_run_requests() -> int:
        return await asyncio.to_thread(
            lambda: GoogleCloudUsage(settings).cloud_run_requests_this_month()
        )

    async def artifact_registry_bytes() -> int:
        return await asyncio.to_thread(lambda: GoogleCloudUsage(settings).artifact_registry_bytes())

    async def vcpu_seconds() -> int:
        return await asyncio.to_thread(
            lambda: GoogleCloudUsage(settings).cloud_run_vcpu_seconds_this_month()
        )

    async def memory_gib_seconds() -> int:
        return await asyncio.to_thread(
            lambda: GoogleCloudUsage(settings).cloud_run_memory_gib_seconds_this_month()
        )

    async def log_ingest_bytes() -> int:
        return await asyncio.to_thread(
            lambda: GoogleCloudUsage(settings).log_ingest_bytes_this_month()
        )

    async def neon_compute_seconds() -> int:
        return await asyncio.to_thread(_neon_compute_seconds, settings)

    return {
        "neon_storage": lambda: _neon_storage_bytes(settings),
        "neon_compute": neon_compute_seconds,
        "cloud_run_requests": cloud_run_requests,
        "email_sends": lambda: _email_sends_24h(settings),
        "r2_storage": r2_storage_bytes,
        "artifact_registry": artifact_registry_bytes,
        "cloud_run_vcpu_seconds": vcpu_seconds,
        "cloud_run_memory_gib_seconds": memory_gib_seconds,
        "email_sends_month": lambda: _email_sends_month(settings),
        "log_ingest_bytes": log_ingest_bytes,
        "paying_customers": lambda: _business_count(settings, paying_customers),
        "monthly_active_users": lambda: _business_count(
            settings, lambda conn: mau_report(conn, now=datetime.now(UTC)).total
        ),
    }


def _run_jobs_tick(settings: Settings) -> TickReport:
    from flo.api.document_types import register_document_types

    register_document_types()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    database_url = settings.database_url.get_secret_value()
    connection = psycopg.connect(database_url)
    try:
        with psycopg.connect(database_url) as due:
            rfq_lifecycle.enqueue_due(due)  # each tick: RFQs past their deadline close this minute
            reporting.enqueue_due(due)  # only organizations whose summary is behind the ledger
            reporting.enqueue_purge_due(due)  # export files past their seven days
            tenant_export.enqueue_purge_due(due)  # full-tenant exports past their seven days
            enqueue_pending_purge(due)  # uploads that never got their row, a day later
            tenant_export.fail_stuck(due, lambda: create_storage(settings))  # workers that died
        jobs = JobRunner(
            cast(RunnerConnection, connection),
            {
                "budget-reconcile": job_handler(lambda: psycopg.connect(database_url)),
                reporting.JOB_KIND: reporting.job_handler(lambda: psycopg.connect(database_url)),
                reporting.EXPORT_JOB_KIND: reporting.export_job_handler(
                    lambda: psycopg.connect(database_url),
                    cast(PermissionResolverFactory, production_authorization_resolver),
                    lambda: create_storage(settings),
                ),
                reporting.PURGE_JOB_KIND: reporting.purge_job_handler(
                    lambda: psycopg.connect(database_url), lambda: create_storage(settings)
                ),
                tenant_export.EXPORT_JOB_KIND: tenant_export.export_job_handler(
                    lambda: psycopg.connect(database_url), lambda: create_storage(settings)
                ),
                tenant_export.PURGE_JOB_KIND: tenant_export.purge_job_handler(
                    lambda: psycopg.connect(database_url), lambda: create_storage(settings)
                ),
                PENDING_PURGE_JOB_KIND: pending_purge_handler(
                    lambda: psycopg.connect(database_url), lambda: create_storage(settings)
                ),
                "approval.reminders": reminders_job_handler(lambda: psycopg.connect(database_url)),
                DOMAIN_CHECK_JOB: _domain_check_job(settings),
                rfq_lifecycle.JOB_KIND: rfq_lifecycle.job_handler(
                    lambda: psycopg.connect(database_url)
                ),
                vendor_expiry.JOB_KIND: vendor_expiry.job_handler(
                    lambda: psycopg.connect(database_url)
                ),
                notification_digest.JOB_KIND: notification_digest.job_handler(
                    lambda: psycopg.connect(database_url)
                ),
                collaboration_jobs.JOB_KIND: collaboration_jobs.job_handler(
                    lambda: psycopg.connect(database_url), lambda: create_hash_lookup(settings)
                ),
                **import_handlers(
                    lambda: psycopg.connect(database_url),
                    cast(PermissionResolverFactory, production_authorization_resolver),
                ),
            },
            random_fraction=random.random,
        ).run(25.0)
        # read once, in its own transaction: a bare SELECT here would open an implicit one and
        # `connection.close()` would roll back every `sent` the dispatcher commits as savepoints
        with connection.transaction():
            domain_status = latest_domain_status(connection)
        outbox = OutboxDispatcher(
            cast(DispatcherConnection, connection),
            {
                "email": email_handler(
                    create_email_sender(settings),
                    domain_gate=po_domain_gate(settings, domain_status),
                )
            },
            random_fraction=random.random,
            email_daily_cap=settings.email_daily_cap,
            email_transactional_reserve=settings.email_transactional_reserve,
        ).run(25.0)
    finally:
        connection.close()
    return TickReport(
        jobs=TickComponentSummary(
            claimed=jobs.claimed,
            done=jobs.done,
            retried=jobs.retried,
            dead=jobs.dead,
        ),
        outbox=TickComponentSummary(
            claimed=outbox.claimed,
            done=outbox.sent,
            retried=outbox.retried,
            dead=outbox.dead,
        ),
    )


def get_tick_processor(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> TickProcessor:
    """Build the cron worker without doing work during dependency resolution."""

    async def process() -> TickReport:
        return await asyncio.to_thread(_run_jobs_tick, settings)

    return process


async def collect_quota_readings(
    collectors: Mapping[str, QuotaCollector], *, email_daily_cap: int = EMAIL_DAILY_CAP
) -> list[quota.Reading]:
    """Run every required collector; one failing never hides the others."""

    expected = set(QUOTA_POLICIES)
    actual = set(collectors)
    if missing := expected - actual:
        raise RuntimeError(f"MISSING quota collectors: {', '.join(sorted(missing))}")
    if unexpected := actual - expected:
        raise RuntimeError(f"unexpected quota collectors: {', '.join(sorted(unexpected))}")

    async def collect(metric: str) -> quota.Reading:
        policy = QUOTA_POLICIES[metric]
        if metric == "email_sends":
            policy = replace(policy, limit=email_daily_cap)
        value: int | None = None
        error: str | None = None
        try:
            value = await collectors[metric]()
            if value < 0:
                raise RuntimeError("negative value")
        except QuotaNotConfigured:
            error = "not_configured"
        except Exception:
            # the metric id only: provider text can carry hosts and credentials (SEC-011)
            _logger.error("quota collection failed metric=%s runbook=%s", metric, quota.RUNBOOK)
            value, error = None, "collector_failed"
        return quota.Reading(
            metric=metric,
            current=value,
            trigger=policy.trigger,
            limit=policy.limit,
            unit=policy.unit,
            action=policy.action,
            cost=policy.cost,
            error=error,
        )

    return list(await asyncio.gather(*(collect(metric) for metric in QUOTA_POLICIES)))


def _record_quota(settings: Settings, readings: list[quota.Reading]) -> dict[str, quota.State]:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    try:
        with psycopg.connect(
            settings.database_url.get_secret_value(), autocommit=True
        ) as connection:
            return {reading.metric: quota.record(connection, reading) for reading in readings}
    except psycopg.Error:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE) from None


def build_quota_report(
    readings: list[quota.Reading], states: Mapping[str, quota.State]
) -> QuotaReport:
    metrics: dict[str, QuotaMetric] = {}
    alerts: list[QuotaAlert] = []
    for reading in readings:
        state = states[reading.metric]
        alert = None
        if state.step and state.error is None:
            alert = QuotaAlert(
                metric=reading.metric,
                threshold_percent=state.step,
                action=reading.action,
                cost=reading.cost,
                runbook=quota.RUNBOOK,
            )
            alerts.append(alert)
        metrics[reading.metric] = QuotaMetric(
            current=state.current,
            limit=reading.limit,
            trigger=reading.trigger,
            unit=QUOTA_POLICIES[reading.metric].unit,
            percentage=None
            if state.current is None
            else round(state.current * 100 / reading.limit, 2),
            share_percent=None if state.share_percent is None else float(state.share_percent),
            step=cast(Literal[0, 60, 80, 90, 100], state.step),
            measured_at=state.measured_at,
            stale=state.stale,
            error=state.error,
            alert=alert,
        )
    return QuotaReport(metrics=metrics, alerts=tuple(alerts))


router = APIRouter(dependencies=[Depends(require_origin_secret)])


@router.get(
    "/internal/health/quota",
    response_model=QuotaReport,
    include_in_schema=False,
)
@public_route
async def quota_health(
    collectors: Annotated[Mapping[str, QuotaCollector], Depends(get_quota_collectors)],
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> QuotaReport | JSONResponse:
    """Measure, persist and report free-tier usage; 503 when any collector failed."""

    readings = await collect_quota_readings(collectors, email_daily_cap=settings.email_daily_cap)
    states = await asyncio.to_thread(_record_quota, settings, readings)
    report = build_quota_report(readings, states)
    if any(reading.error == "collector_failed" for reading in readings):
        # the cron run must still fail loudly; the body carries what did measure
        return JSONResponse(report.model_dump(mode="json"), status_code=503)
    return report


def _read_mau(settings: Settings) -> MauReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    try:
        with psycopg.connect(settings.database_url.get_secret_value()) as connection:
            return mau_report(connection, now=datetime.now(UTC))
    except psycopg.Error:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE) from None


@router.get(
    "/internal/metrics/mau",
    response_model=MauReport,
    include_in_schema=False,
)
@public_route
async def mau_metrics(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> MauReport:
    """Distinct authenticated users in the last 30 days, per tenant and in total (TEN-003)."""
    return await asyncio.to_thread(_read_mau, settings)


@router.post(
    "/internal/jobs/tick",
    response_model=TickReport,
    include_in_schema=False,
)
@public_route
async def jobs_tick(
    process: Annotated[TickProcessor, Depends(get_tick_processor)],
) -> TickReport:
    """Drain durable asynchronous work for one bounded cron invocation."""

    return await process()


class ReconcileTriggerReport(BaseModel):
    organizations: int


def _run_budget_reconcile(settings: Settings) -> ReconcileTriggerReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        return ReconcileTriggerReport(organizations=reconcile_all(connection))


@router.post(
    "/internal/jobs/budget-reconcile",
    response_model=ReconcileTriggerReport,
    include_in_schema=False,
)
@public_route
async def budget_reconcile(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> ReconcileTriggerReport:
    """Require origin secret and Idempotency-Key; no replay, repeats only append reports."""
    return await asyncio.to_thread(_run_budget_reconcile, settings)


class RequisitionExpiryReport(BaseModel):
    organizations: int
    expired: int


def _run_requisition_expiry(settings: Settings) -> RequisitionExpiryReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    from flo.api.document_types import register_document_types

    register_document_types()
    # autocommit: each requisition expires in its own tenant transaction.
    with (
        psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as connection,
        correlation_context("requisition-expiry"),
    ):
        with connection.transaction():
            orgs = connection.execute(
                "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
            ).fetchall()
        expired = sum(expire_org(connection, Scope(cast(UUID, row[0]))) for row in orgs)
        return RequisitionExpiryReport(organizations=len(orgs), expired=expired)


@router.post(
    "/internal/jobs/requisition-expiry",
    response_model=RequisitionExpiryReport,
    include_in_schema=False,
)
@public_route
async def requisition_expiry(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> RequisitionExpiryReport:
    """Require origin secret and Idempotency-Key; never replayed.

    Replay contract: each requisition expires in its own transaction, only from
    `sourcing_in_progress`, with the release key `req:<id>:release:<round>:expired`, so a
    second call expires nothing already expired and releases nothing twice.
    """
    return await asyncio.to_thread(_run_requisition_expiry, settings)


class BusinessMonitorReport(BaseModel):
    organizations: int
    alerts: int


def _run_business_monitors(settings: Settings) -> BusinessMonitorReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    # autocommit: each figure is read in its own tenant transaction.
    with (
        psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as connection,
        correlation_context("business-monitors"),
    ):
        report = monitors.run(connection, now=datetime.now(UTC))
    if report.failures:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE)
    return BusinessMonitorReport(organizations=report.organizations, alerts=report.alerts)


@router.post(
    "/internal/jobs/business-monitors",
    response_model=BusinessMonitorReport,
    include_in_schema=False,
)
@public_route
async def business_monitors(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> BusinessMonitorReport:
    """Require origin secret and Idempotency-Key; never replayed: it only reads and logs."""
    return await asyncio.to_thread(_run_business_monitors, settings)


class TrialJobReport(BaseModel):
    organizations: int
    deleted: int


def _run_trials(settings: Settings) -> TrialJobReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    # autocommit: each tenant is handled in its own transaction.
    with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as connection:
        report = trial.run(connection, datetime.now(UTC), trial.production_storage(settings))
    if report.failures:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE)
    return TrialJobReport(organizations=report.organizations, deleted=report.deleted)


@router.post("/internal/jobs/trials", response_model=TrialJobReport, include_in_schema=False)
@public_route
async def trials(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> TrialJobReport:
    """Require origin secret and Idempotency-Key; never replayed.

    Replay contract: each tenant is read again under its row lock, an ended trial is not
    suspended again, each notice is recorded per person and end date, and a deletion needs a
    warning delivered 14 days earlier. Runs with trials switched off too: those given must end.
    """
    return await asyncio.to_thread(_run_trials, settings)


def _run_approval_reminders(settings: Settings) -> ReminderReport:
    from flo.api.document_types import register_document_types

    register_document_types()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        return run_approval_reminders(connection)


@router.post(
    "/internal/jobs/approval-reminders",
    response_model=ReminderReport,
    include_in_schema=False,
)
@public_route
async def approval_reminders(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> ReminderReport:
    """Require origin secret and Idempotency-Key; one digest per person per day, never replayed."""
    return await asyncio.to_thread(_run_approval_reminders, settings)


class VendorExpiryTriggerReport(BaseModel):
    organizations: int


def _run_vendor_document_expiry(settings: Settings) -> VendorExpiryTriggerReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        return VendorExpiryTriggerReport(organizations=vendor_expiry.enqueue_all(connection))


@router.post(
    "/internal/jobs/vendor-document-expiry",
    response_model=VendorExpiryTriggerReport,
    include_in_schema=False,
)
@public_route
async def vendor_document_expiry(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> VendorExpiryTriggerReport:
    """Require origin secret and Idempotency-Key; never replayed. Only queues tenant jobs.

    A repeat queues another job per organization; a document is notified once per threshold
    (stamped on the row), so extra runs send nothing.
    """
    return await asyncio.to_thread(_run_vendor_document_expiry, settings)


class NotificationDigestTriggerReport(BaseModel):
    organizations: int


def _run_notification_digest(settings: Settings) -> NotificationDigestTriggerReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        return NotificationDigestTriggerReport(
            organizations=notification_digest.enqueue_all(connection)
        )


@router.post(
    "/internal/jobs/notification-digest",
    response_model=NotificationDigestTriggerReport,
    include_in_schema=False,
)
@public_route
async def notification_digests(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> NotificationDigestTriggerReport:
    """Require origin secret and Idempotency-Key; never replayed. Only queues tenant jobs.

    A repeat queues another job per organization; a person gets one digest per UTC day.
    """
    return await asyncio.to_thread(_run_notification_digest, settings)


def _read_feedback(settings: Settings, since: datetime | None) -> list[FeedbackReport]:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        return support_service.list_for_operator(connection, since)


@router.get(
    "/internal/feedback",
    response_model=list[FeedbackReport],
    include_in_schema=False,
)
@public_route
async def feedback_reports(
    settings: Annotated[Settings, Depends(get_internal_settings)],
    since: datetime | None = None,
) -> list[FeedbackReport]:
    """Operator read of every tenant's feedback, newest first, no person identifier."""
    return await asyncio.to_thread(_read_feedback, settings, since)


def fetch_fx(url: str) -> bytes:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise FeedFailure("network")
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=10) as response:  # noqa: S310
            if urllib.parse.urlsplit(response.geturl()).scheme != "https":
                raise FeedFailure("network")
            if response.status != 200:
                raise FeedFailure("http_status")
            payload = response.read(MAX_BYTES + 1)
    except FeedFailure:
        raise
    except urllib.error.HTTPError:
        raise FeedFailure("http_status") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise FeedFailure("network") from None
    if len(payload) > MAX_BYTES:
        raise FeedFailure("too_large")
    return cast(bytes, payload)


def get_fx_fetcher() -> Fetcher:
    return fetch_fx


def _run_fx_ingest(settings: Settings, fetcher: Fetcher) -> FxIngestReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as connection:
        try:
            return ingest(connection, settings.fx_feed_url, fetcher=fetcher)
        except FeedFailure:
            raise ProblemError(
                ErrorCode.SERVICE_UNAVAILABLE, checks={"problem": "fx_feed_unavailable"}
            ) from None


@router.post("/internal/jobs/fx-ingest", response_model=FxIngestReport, include_in_schema=False)
@public_route
async def fx_ingest(
    settings: Annotated[Settings, Depends(get_internal_settings)],
    fetcher: Annotated[Fetcher, Depends(get_fx_fetcher)],
) -> FxIngestReport:
    """Require origin secret and Idempotency-Key, no replay; repeats retain existing rates."""
    return await asyncio.to_thread(_run_fx_ingest, settings, fetcher)


class EmailDomainCheckReport(BaseModel):
    spf: Literal["pass", "fail", "unknown"]
    dkim: Literal["pass", "fail", "unknown"]


def _run_email_domain_check(settings: Settings) -> EmailDomainCheckReport:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    try:
        status = create_domain_checker(settings).domain_status()
    except (TransientEmailError, PermanentEmailError):
        # no row: the last stored status stays in force, so a provider blip stops nothing
        raise ProblemError(
            ErrorCode.SERVICE_UNAVAILABLE, checks={"problem": "email_domain_check_unavailable"}
        ) from None
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        connection.execute(
            "INSERT INTO email_domain_status (spf, dkim, detail) VALUES (%s, %s, %s)",
            (status.spf, status.dkim, status.detail),
        )
    return EmailDomainCheckReport(spf=status.spf, dkim=status.dkim)


def _domain_check_job(settings: Settings) -> Callable[[Job], None]:
    """A tenant-requested check (E13-S21): one provider call per minute across organizations."""

    def handle(job: Job) -> None:
        if settings.database_url is None:
            raise RuntimeError("DATABASE_URL is not configured")
        with psycopg.connect(settings.database_url.get_secret_value()) as connection:
            check = latest_domain_check(connection)
        if check is not None and check.recent:
            return
        try:
            _run_email_domain_check(settings)
        except ProblemError:
            raise PermanentJobError("email domain check unavailable") from None

    return handle


@router.post(
    "/internal/jobs/email-domain-check",
    response_model=EmailDomainCheckReport,
    include_in_schema=False,
)
@public_route
async def email_domain_check(
    settings: Annotated[Settings, Depends(get_internal_settings)],
) -> EmailDomainCheckReport:
    """Require origin secret and Idempotency-Key; never replayed.

    A repeat appends another status row.
    """
    return await asyncio.to_thread(_run_email_domain_check, settings)
