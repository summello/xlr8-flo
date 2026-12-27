"""Origin-authenticated process and dependency health endpoints."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

import psycopg
import uvicorn
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from flo.api.admin_users import router as admin_users_router
from flo.api.approvals import router as approvals_router
from flo.api.assets import router as assets_router
from flo.api.auth import (
    _database_url,
    production_mfa_service_factory,
    production_session_store_factory,
    require_feature,
)
from flo.api.auth import router as auth_router
from flo.api.authz_factory import production_authorization_resolver
from flo.api.bin import router as bin_router
from flo.api.budget import router as budget_router
from flo.api.catalogue import router as catalogue_router
from flo.api.collaboration import router as collaboration_router
from flo.api.customfields import router as customfields_router
from flo.api.document_types import register_document_types
from flo.api.feedback import router as feedback_router
from flo.api.fiscal import router as fiscal_router
from flo.api.fixed_assets import router as fixed_assets_router
from flo.api.fx import router as fx_router
from flo.api.imports import router as imports_router
from flo.api.internal import router as internal_router
from flo.api.invitations import router as invitations_router
from flo.api.labels import router as labels_router
from flo.api.master import router as master_router
from flo.api.mcp import router as mcp_router
from flo.api.notifications import router as notifications_router
from flo.api.oauth import router as oauth_router
from flo.api.operator import router as operator_router
from flo.api.org import router as org_router
from flo.api.origin_auth import require_origin_secret
from flo.api.preferences import router as preferences_router
from flo.api.projects import router as projects_router
from flo.api.purchasing import router as purchasing_router
from flo.api.purchasing import sending_domain_router, suppressions_router
from flo.api.reporting import breakdown_router as reporting_breakdown_router
from flo.api.reporting import dimensions_router as reporting_dimensions_router
from flo.api.reporting import drill_router as reporting_drill_router
from flo.api.reporting import export_router as reporting_export_router
from flo.api.reporting import exports_router as reporting_exports_router
from flo.api.reporting import router as reporting_router
from flo.api.reporting import shared_views_router as reporting_shared_views_router
from flo.api.reporting import summaries_router as reporting_summaries_router
from flo.api.reporting import time_router as reporting_time_router
from flo.api.requisitions import router as requisitions_router
from flo.api.search import router as search_router
from flo.api.signup import router as signup_router
from flo.api.sourcing import router as sourcing_router
from flo.api.tenant_export import router as tenant_export_router
from flo.api.vendor_questionnaires import router as vendor_questionnaires_router
from flo.api.vendors import router as vendors_router
from flo.api.webhooks import router as webhooks_router
from flo.api.workflows import router as workflows_router
from flo.kernel.authz import PermissionResolverFactory, install_authorization, public_route
from flo.kernel.config import Settings, enforce_argon2_memory_limit
from flo.kernel.errors import ErrorCode, ProblemError, install_problem_details
from flo.kernel.idempotency import install_idempotency
from flo.kernel.idempotency.store import IdempotencyConnection
from flo.kernel.identity import install_mfa_access_gate
from flo.kernel.session import (
    install_browser_security,
    install_csrf_protection,
    install_session_authentication,
)
from flo.kernel.storage import create_storage
from flo.kernel.tenancy.middleware import install_tenant_context
from flo.kernel.tenancy.selection import OrganizationSelectionMiddleware
from flo.kernel.tenancy.suspension import SuspensionMiddleware
from flo.modules.org.service import suspension_of

HealthProbe = Callable[[Settings], Awaitable[None]]


@dataclass(frozen=True)
class ReadinessResult:
    """Non-sensitive result shared by callers within the configured TTL."""

    ready: bool
    checks: Mapping[str, str]


class ReadinessCache:
    """Coalesce dependency checks and briefly cache their result."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._result: ReadinessResult | None = None
        self._expires_at = 0.0

    async def get(
        self,
        settings: Settings,
        probes: Mapping[str, HealthProbe],
    ) -> ReadinessResult:
        """Return a fresh-enough result, allowing only one check in flight."""

        if self._result is not None and time.monotonic() < self._expires_at:
            return self._result

        async with self._lock:
            if self._result is not None and time.monotonic() < self._expires_at:
                return self._result

            result = await _check_readiness(settings, probes)
            self._result = result
            self._expires_at = time.monotonic() + settings.readiness_cache_ttl_seconds
            return result


_readiness_cache = ReadinessCache()

app = FastAPI(
    title="XLR8 FLO API",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    dependencies=[Depends(require_origin_secret)],
)
app.include_router(internal_router)
app.include_router(auth_router)
app.include_router(preferences_router)
app.include_router(admin_users_router)
app.include_router(org_router)
app.include_router(master_router)
app.include_router(customfields_router)
app.include_router(labels_router)
app.include_router(fiscal_router)
app.include_router(fx_router)
app.include_router(projects_router)
app.include_router(assets_router, dependencies=[Depends(require_feature("assets"))])
app.include_router(fixed_assets_router, dependencies=[Depends(require_feature("assets"))])
register_document_types()
app.include_router(collaboration_router)
app.include_router(notifications_router)
app.include_router(feedback_router)
app.include_router(requisitions_router)
app.include_router(bin_router)
app.include_router(vendors_router)
app.include_router(vendor_questionnaires_router)
app.include_router(sourcing_router)
app.include_router(purchasing_router)
app.include_router(suppressions_router)
app.include_router(sending_domain_router)
app.include_router(webhooks_router)
app.include_router(catalogue_router)
app.include_router(budget_router)
app.include_router(reporting_router)
app.include_router(tenant_export_router)
app.include_router(reporting_summaries_router)
app.include_router(reporting_drill_router)
app.include_router(reporting_time_router)
app.include_router(reporting_export_router)
app.include_router(reporting_dimensions_router)
app.include_router(reporting_breakdown_router)
app.include_router(reporting_shared_views_router)
app.include_router(reporting_exports_router)
app.include_router(search_router)
app.include_router(imports_router)
app.include_router(invitations_router)
app.include_router(workflows_router)
app.include_router(approvals_router)
app.include_router(signup_router)
app.include_router(oauth_router)
app.include_router(mcp_router)
app.include_router(operator_router)


install_authorization(
    app,
    cast(PermissionResolverFactory, production_authorization_resolver),
)


@contextmanager
def production_idempotency_connection() -> Iterator[IdempotencyConnection]:
    """Open the transaction used to claim and complete one POST command."""

    settings = Settings()
    try:
        connection = psycopg.connect(_database_url(settings), autocommit=False)
    except psycopg.Error as exc:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE) from exc
    try:
        yield cast(IdempotencyConnection, connection)
    finally:
        connection.close()


def production_suspension(org_id: UUID) -> tuple[datetime | None, int] | None:
    """One indexed read of the global registry per authenticated request."""

    try:
        with psycopg.connect(_database_url(Settings()), autocommit=True) as connection:
            return suspension_of(connection, org_id)
    except psycopg.Error as exc:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE) from exc


# Starlette prepends user middleware. Request flow is CSRF -> session -> tenancy;
# correlation then serializes their failures, and browser headers wrap every path.
install_idempotency(app, production_idempotency_connection)
app.add_middleware(SuspensionMiddleware, lookup=production_suspension)  # after tenancy, before keys
install_tenant_context(app)
app.add_middleware(OrganizationSelectionMiddleware)
install_mfa_access_gate(app, production_mfa_service_factory())
install_session_authentication(app, production_session_store_factory())
install_csrf_protection(app)
install_problem_details(app)
install_browser_security(app)


def get_settings() -> Settings:
    """Load current process configuration for a request."""

    return Settings()


async def check_database(settings: Settings) -> None:
    """Open a PostgreSQL connection and execute a minimal query."""

    if settings.database_url is None:
        raise RuntimeError("database is not configured")

    connection = await psycopg.AsyncConnection.connect(settings.database_url.get_secret_value())
    try:
        await connection.execute("SELECT 1")
    finally:
        await connection.close()


async def check_storage(settings: Settings) -> None:
    """Authenticate and list the private bucket without exposing configuration."""

    storage = create_storage(settings)
    await asyncio.to_thread(storage.usage_bytes)


def get_readiness_probes() -> Mapping[str, HealthProbe]:
    """Return dependency probes in stable response order."""

    return {"database": check_database, "storage": check_storage}


def get_readiness_cache() -> ReadinessCache:
    """Return the process-wide readiness single-flight cache."""

    return _readiness_cache


async def _probe(
    probe: HealthProbe,
    settings: Settings,
) -> str:
    try:
        async with asyncio.timeout(settings.readiness_timeout_seconds):
            await probe(settings)
    except TimeoutError:
        return "timeout"
    except Exception:
        return "error"
    return "ok"


async def _check_readiness(
    settings: Settings,
    probes: Mapping[str, HealthProbe],
) -> ReadinessResult:
    names = list(probes)
    results = await asyncio.gather(*(_probe(probes[name], settings) for name in names))
    checks = dict(zip(names, results, strict=True))
    return ReadinessResult(
        ready=all(result == "ok" for result in results),
        checks=checks,
    )


@app.get("/healthz", include_in_schema=False)
@public_route
async def healthz() -> dict[str, str]:
    """Report only that the API process can serve requests."""

    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
@public_route
async def readyz(
    settings: Annotated[Settings, Depends(get_settings)],
    probes: Annotated[Mapping[str, HealthProbe], Depends(get_readiness_probes)],
    cache: Annotated[ReadinessCache, Depends(get_readiness_cache)],
) -> JSONResponse:
    """Report bounded, per-dependency readiness without leaking internal details."""

    result = await cache.get(settings, probes)
    if not result.ready:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE, checks=result.checks)

    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "checks": result.checks,
        },
    )


def main() -> None:
    """Run the API server as the container's signal-receiving process."""

    settings = Settings()
    enforce_argon2_memory_limit(settings)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.port,
        server_header=False,
        timeout_graceful_shutdown=settings.graceful_shutdown_timeout_seconds,
    )


if __name__ == "__main__":
    main()
