"""Parse and authorize KPI definition and value reads (E15-S01); logic lives in reporting."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from flo.api.admin_users import organization_target
from flo.api.budget import project_target, summary_target
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, require, require_granted
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import current_scope
from flo.kernel.xlsx import XLSX_TYPE
from flo.modules.budget.service import Period
from flo.modules.identity.models import AuthorizationContext
from flo.modules.reporting import service
from flo.modules.reporting.kpis import REGISTRY, Audience
from flo.modules.reporting.schemas import (
    DrillDocumentPage,
    DrillOrganization,
    DrillProjectNode,
    DrillUnitNode,
    KpiDefinitionRead,
    KpiScope,
    KpiValueRead,
    SummaryStatus,
    TimeGrain,
    TimeSeriesRead,
)

router = APIRouter(prefix="/api/v1/reporting/kpis", tags=["reporting"])
summaries_router = APIRouter(prefix="/api/v1/reporting/summaries", tags=["reporting"])
drill_router = APIRouter(prefix="/api/v1/reporting/drill", tags=["reporting"])
time_router = APIRouter(prefix="/api/v1/reporting/time-series", tags=["reporting"])

export_router = APIRouter(prefix="/api/v1/reporting/export", tags=["reporting"])

GroupMark = Literal[",", ".", " ", "\u00a0", "\u202f", "'", "\u2019", ""]
PageSize = Annotated[int, Query(ge=1, le=50)]
Granted = Annotated[GrantedScopes, Depends(require_granted("report.view"))]


def values_target(
    connection: Connection, unit_id: UUID | None = None, project_id: UUID | None = None
) -> TargetProtocol:
    if unit_id is not None and project_id is not None:
        raise ProblemError(ErrorCode.VALIDATION_FAILED, detail="Supply unit_id or project_id.")
    if project_id is not None:
        return project_target(project_id, connection)
    return summary_target(connection, unit_id)


@router.get("/", response_model=list[KpiDefinitionRead])
def list_kpis(granted: Granted, audience: Audience | None = None) -> list[KpiDefinitionRead]:
    # Definitions are code constants, no tenant data: any report.view grant reads them (D-55).
    if not granted:
        raise ProblemError(ErrorCode.FORBIDDEN)
    return [
        KpiDefinitionRead.model_validate({**k.__dict__, "audiences": sorted(k.audiences)})
        for _, k in sorted(REGISTRY.items())
        if audience is None or audience in k.audiences
    ]


@router.get("/{code}/values", response_model=KpiValueRead)
def read_kpi_value(
    code: str,
    context: Annotated[AuthorizationContext, Depends(require("report.view", values_target))],
    connection: Connection,
    granted: Annotated[GrantedScopes, Depends(require_granted("report.view"))],
    unit_id: UUID | None = None,
    project_id: UUID | None = None,
    period: Period = "life",
    as_of: date | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> KpiValueRead:
    target = (
        KpiScope(kind="project", id=project_id)
        if project_id
        else KpiScope(kind="unit", id=unit_id)
        if unit_id
        else KpiScope(kind="organization", id=None)
    )
    return service.values(
        connection, current_scope(), [code], target, period, as_of, start, end, granted=granted
    )[0]


# "Your projects" (D-56): its own paths, because the guard differs from the organization's.
@router.get("/{code}/mine", response_model=KpiValueRead)
def read_my_kpi_value(
    code: str,
    connection: Connection,
    granted: Granted,
    period: Period = "life",
    as_of: date | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> KpiValueRead:
    if not granted:
        raise ProblemError(ErrorCode.FORBIDDEN)
    target = KpiScope(kind="mine", id=None)
    return service.values(
        connection, current_scope(), [code], target, period, as_of, start, end, granted=granted
    )[0]


@time_router.get("/mine", response_model=TimeSeriesRead)
def read_my_time_series(
    connection: Connection,
    granted: Granted,
    grain: TimeGrain,
    period: Period,
    as_of: date | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> TimeSeriesRead:
    if not granted:
        raise ProblemError(ErrorCode.FORBIDDEN)
    target = KpiScope(kind="mine", id=None)
    return service.time_series(
        connection, current_scope(), target, grain, period, as_of, start, end, granted=granted
    )


@time_router.get("", response_model=TimeSeriesRead)
def read_time_series(
    context: Annotated[AuthorizationContext, Depends(require("report.view", values_target))],
    connection: Connection,
    granted: Granted,
    grain: TimeGrain,
    period: Period,
    unit_id: UUID | None = None,
    project_id: UUID | None = None,
    as_of: date | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> TimeSeriesRead:
    target = (
        KpiScope(kind="project", id=project_id)
        if project_id
        else KpiScope(kind="unit", id=unit_id)
        if unit_id
        else KpiScope(kind="organization", id=None)
    )
    return service.time_series(
        connection,
        current_scope(),
        target,
        grain,
        period,
        as_of,
        start,
        end,
        granted=granted,
    )


@summaries_router.get("", response_model=list[SummaryStatus])
def list_summaries(
    context: Annotated[AuthorizationContext, Depends(require("report.view", organization_target))],
    connection: Connection,
) -> list[SummaryStatus]:
    return [service.summary_status(connection, current_scope())]


def drill_unit_target(unit_id: UUID, connection: Connection) -> TargetProtocol:
    return summary_target(connection, unit_id)


@drill_router.get("", response_model=DrillOrganization)
def drill_organization(
    context: Annotated[AuthorizationContext, Depends(require("report.view", organization_target))],
    connection: Connection,
    granted: Granted,
    cursor: str | None = None,
    page_size: PageSize = 50,
) -> DrillOrganization:
    return service.organization(connection, current_scope(), cursor, page_size, granted=granted)


@drill_router.get("/units/{unit_id}", response_model=DrillUnitNode)
def drill_unit(
    unit_id: UUID,
    context: Annotated[AuthorizationContext, Depends(require("report.view", drill_unit_target))],
    connection: Connection,
    granted: Granted,
    cursor: str | None = None,
    page_size: PageSize = 50,
) -> DrillUnitNode:
    return service.unit(connection, current_scope(), unit_id, cursor, page_size, granted=granted)


@drill_router.get("/projects/{project_id}", response_model=DrillProjectNode)
def drill_project(
    project_id: UUID,
    context: Annotated[AuthorizationContext, Depends(require("report.view", project_target))],
    connection: Connection,
    granted: Granted,
    cursor: str | None = None,
    page_size: PageSize = 50,
) -> DrillProjectNode:
    return service.project(
        connection, current_scope(), project_id, cursor, page_size, granted=granted
    )


@drill_router.get("/projects/{project_id}/documents", response_model=DrillDocumentPage)
def drill_documents(
    project_id: UUID,
    context: Annotated[AuthorizationContext, Depends(require("report.view", project_target))],
    connection: Connection,
    granted: Granted,
    requisitions: Annotated[GrantedScopes, Depends(require_granted("requisition.view"))],
    purchase_orders: Annotated[GrantedScopes, Depends(require_granted("purchase_order.view"))],
    cursor: str | None = None,
    page_size: PageSize = 50,
) -> DrillDocumentPage:
    return service.documents(
        connection,
        current_scope(),
        project_id,
        cursor,
        page_size,
        granted=granted,
        requisitions=requisitions,
        purchase_orders=purchase_orders,
    )


def _kpi_scope(unit_id: UUID | None, project_id: UUID | None) -> KpiScope:
    if project_id:
        return KpiScope(kind="project", id=project_id)
    if unit_id:
        return KpiScope(kind="unit", id=unit_id)
    return KpiScope(kind="organization", id=None)


@export_router.get(
    "",
    response_class=Response,
    responses={200: {"content": {"text/html": {}, "application/pdf": {}, XLSX_TYPE: {}}}},
)
def export_report(
    context: Annotated[AuthorizationContext, Depends(require("report.view", values_target))],
    connection: Connection,
    granted: Granted,
    fmt: Annotated[service.Format, Query(alias="format")],
    unit_id: UUID | None = None,
    project_id: UUID | None = None,
    grain: service.Grain = "month",
    period: service.ChartPeriod = "fiscal_year",
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    time_zone: str = "UTC",
    decimal_mark: Literal[".", ","] = ".",
    group_mark: GroupMark = ",",
) -> Response:
    file = service.export_report(
        connection,
        current_scope(),
        context.user_id,
        _kpi_scope(unit_id, project_id),
        service.ExportView(grain, period, start, end),
        fmt,
        time_zone,
        service.Marks(decimal_mark, group_mark),
        granted=granted,
    )
    return Response(
        file.data,
        media_type=file.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{file.filename}"',
            "Cache-Control": "no-store",
        },
    )
