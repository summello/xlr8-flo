"""Parse and authorize KPI definition and value reads (E15-S01); logic lives in reporting."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from flo.api.admin_users import organization_target
from flo.api.budget import project_target, summary_target
from flo.api.imports import StoragePort
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import (
    GrantedScopes,
    permits,
    require,
    require_granted,
    require_member,
)
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import current_scope
from flo.kernel.throttle import EXPORTS, per_identity
from flo.kernel.xlsx import XLSX_TYPE
from flo.modules.budget.service import Period
from flo.modules.customfields import service as customfields
from flo.modules.identity.models import AuthorizationContext
from flo.modules.reporting import service
from flo.modules.reporting.kpis import REGISTRY, Audience
from flo.modules.reporting.schemas import (
    BreakdownRead,
    DrillDocumentPage,
    DrillOrganization,
    DrillProjectNode,
    DrillUnitNode,
    KpiDefinitionRead,
    KpiScope,
    KpiValueRead,
    ReportExportRead,
    SharedViewList,
    SharedViewRead,
    SharedViewWrite,
    SummaryStatus,
    TimeGrain,
    TimeSeriesRead,
)

router = APIRouter(prefix="/api/v1/reporting/kpis", tags=["reporting"])
summaries_router = APIRouter(prefix="/api/v1/reporting/summaries", tags=["reporting"])
drill_router = APIRouter(prefix="/api/v1/reporting/drill", tags=["reporting"])
time_router = APIRouter(prefix="/api/v1/reporting/time-series", tags=["reporting"])

export_router = APIRouter(prefix="/api/v1/reporting/export", tags=["reporting"])
shared_views_router = APIRouter(prefix="/api/v1/reporting/shared-views", tags=["reporting"])

dimensions_router = APIRouter(prefix="/api/v1/reporting/dimensions", tags=["reporting"])
breakdown_router = APIRouter(prefix="/api/v1/reporting/breakdown", tags=["reporting"])
exports_router = APIRouter(prefix="/api/v1/reporting/exports", tags=["reporting"])

GroupMark = Literal[",", ".", " ", "\u00a0", "\u202f", "'", "\u2019", ""]
THROTTLED = [Depends(per_identity(EXPORTS))]
PageSize = Annotated[int, Query(ge=1, le=50)]
Granted = Annotated[GrantedScopes, Depends(require_granted("report.view"))]
TagFilter = Annotated[list[UUID] | None, Query()]


def filtered_granted(
    request: Request,
    connection: Connection,
    granted: Granted,
    tag: TagFilter = None,
    no_value: TagFilter = None,
) -> GrantedScopes:
    # An empty grant stays as it is, so the route's own 403 still answers.
    if not (tag or no_value) or not granted:
        return granted
    if request.query_params.get("project_id") is not None:  # read, never declared
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            detail="Tag filters apply to organisation, unit and Your projects reports.",
            checks={"problem": "filter_not_applicable"},
        )
    roots = customfields.matching_roots(
        connection, current_scope(), granted, tag or [], no_value or []
    )
    return service.narrow(connection, current_scope(), granted, roots or frozenset())


Filtered = Annotated[GrantedScopes, Depends(filtered_granted)]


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
    granted: Filtered,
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
    filtered: Filtered,
    period: Period = "life",
    as_of: date | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> KpiValueRead:
    if not granted:
        raise ProblemError(ErrorCode.FORBIDDEN)
    target = KpiScope(kind="mine", id=None)
    return service.values(
        connection, current_scope(), [code], target, period, as_of, start, end, granted=filtered
    )[0]


@time_router.get("/mine", response_model=TimeSeriesRead)
def read_my_time_series(
    connection: Connection,
    granted: Granted,
    filtered: Filtered,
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
        connection, current_scope(), target, grain, period, as_of, start, end, granted=filtered
    )


@time_router.get("", response_model=TimeSeriesRead)
def read_time_series(
    context: Annotated[AuthorizationContext, Depends(require("report.view", values_target))],
    connection: Connection,
    granted: Filtered,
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
    granted: Filtered,
    cursor: str | None = None,
    page_size: PageSize = 50,
) -> DrillOrganization:
    return service.organization(connection, current_scope(), cursor, page_size, granted=granted)


@drill_router.get("/units/{unit_id}", response_model=DrillUnitNode)
def drill_unit(
    unit_id: UUID,
    context: Annotated[AuthorizationContext, Depends(require("report.view", drill_unit_target))],
    connection: Connection,
    granted: Filtered,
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
    dependencies=THROTTLED,
    response_class=Response,
    responses={200: {"content": {"text/html": {}, "application/pdf": {}, XLSX_TYPE: {}}}},
)
def export_report(
    context: Annotated[AuthorizationContext, Depends(require("report.view", values_target))],
    connection: Connection,
    granted: Filtered,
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
    tag: TagFilter = None,
    no_value: TagFilter = None,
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
        filters=service.filter_labels(
            connection, current_scope(), granted, tag or [], no_value or []
        ),
    )
    return _download(file)


def _download(file: service.ExportFile) -> Response:
    return Response(
        file.data,
        media_type=file.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{file.filename}"',
            "Cache-Control": "no-store",
        },
    )


@dimensions_router.get("", response_model=list[customfields.ReportDimensionRead])
def list_dimensions(
    connection: Connection, granted: Granted
) -> list[customfields.ReportDimensionRead]:
    if not granted:
        raise ProblemError(ErrorCode.FORBIDDEN)
    return customfields.reportable_groups(connection, current_scope(), granted)


@breakdown_router.get("", response_model=BreakdownRead)
def read_breakdown(
    group_id: UUID,
    context: Annotated[AuthorizationContext, Depends(require("report.view", summary_target))],
    connection: Connection,
    caller: Granted,
    granted: Filtered,
    unit_id: UUID | None = None,
) -> BreakdownRead:
    return service.breakdown(
        connection,
        current_scope(),
        group_id,
        _kpi_scope(unit_id, None),
        granted=granted,
        caller=caller,
    )


@breakdown_router.get("/mine", response_model=BreakdownRead)
def read_my_breakdown(
    group_id: UUID, connection: Connection, caller: Granted, granted: Filtered
) -> BreakdownRead:
    if not caller:
        raise ProblemError(ErrorCode.FORBIDDEN)
    return service.breakdown(
        connection,
        current_scope(),
        group_id,
        KpiScope(kind="mine", id=None),
        granted=granted,
        caller=caller,
    )


# Governed shared views (E15-S16). report.publish is checked at the organisation (D-57).
PublishContext = Annotated[
    AuthorizationContext, Depends(require("report.publish", organization_target))
]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _readable_target(request: Request, connection: Connection, body: SharedViewWrite) -> None:
    """D-63: a publisher needs report.view at the target; an unreadable unit or project is 404."""
    target = values_target(connection, body.unit_id, body.project_id)
    if not permits(request, "report.view", target):
        organization = body.unit_id is None and body.project_id is None
        raise ProblemError(ErrorCode.FORBIDDEN if organization else ErrorCode.NOT_FOUND)


def _etag(response: Response, view: SharedViewRead) -> SharedViewRead:
    response.headers["ETag"] = f'"{view.version}"'
    return view


@shared_views_router.get("", response_model=SharedViewList)
def list_shared_views(request: Request, connection: Connection, granted: Granted) -> SharedViewList:
    shared = service.SharedViewService(connection, current_scope(), granted.user_id)
    return SharedViewList(
        views=shared.list(granted) if granted else [],
        can_publish=permits(request, "report.publish", organization_target()),
    )


@shared_views_router.post("", status_code=201, response_model=SharedViewRead)
def publish_shared_view(
    body: SharedViewWrite,
    request: Request,
    context: PublishContext,
    connection: Connection,
    response: Response,
    granted: Granted,
) -> SharedViewRead:
    _readable_target(request, connection, body)
    shared = service.SharedViewService(connection, current_scope(), context.user_id)
    return _etag(response, shared.publish(body, granted))


@shared_views_router.put("/{id}", response_model=SharedViewRead)
def update_shared_view(
    id: UUID,
    body: SharedViewWrite,
    request: Request,
    context: PublishContext,
    connection: Connection,
    granted: Granted,
    response: Response,
    if_match: IfMatch = None,
) -> SharedViewRead:
    _readable_target(request, connection, body)
    shared = service.SharedViewService(connection, current_scope(), context.user_id)
    return _etag(response, shared.update(id, body, if_match, granted))


@shared_views_router.post("/{id}/retire", response_model=SharedViewRead)
def retire_shared_view(
    id: UUID,
    context: PublishContext,
    connection: Connection,
    granted: Granted,
    response: Response,
    if_match: IfMatch = None,
) -> SharedViewRead:
    shared = service.SharedViewService(connection, current_scope(), context.user_id)
    return _etag(response, shared.retire(id, if_match, granted))


class ReportExportRequest(BaseModel):
    """The same choices as ``GET /reporting/export``, in the body so idempotency hashes them."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    format: service.Format
    unit_id: UUID | None = None
    project_id: UUID | None = None
    grain: service.Grain = "month"
    period: service.ChartPeriod = "fiscal_year"
    start: date | None = Field(default=None, alias="from")
    end: date | None = Field(default=None, alias="to")
    time_zone: str = "UTC"
    decimal_mark: Literal[".", ","] = "."
    group_mark: GroupMark = ","


def export_body_target(body: ReportExportRequest, connection: Connection) -> TargetProtocol:
    return values_target(connection, unit_id=body.unit_id, project_id=body.project_id)


Member = Annotated[IdentityId, Depends(require_member())]


@exports_router.post("", status_code=202, response_model=ReportExportRead, dependencies=THROTTLED)
def request_export(
    body: ReportExportRequest,
    context: Annotated[AuthorizationContext, Depends(require("report.view", export_body_target))],
    connection: Connection,
) -> ReportExportRead:
    return service.request_export(
        connection,
        current_scope(),
        context.user_id,
        _kpi_scope(body.unit_id, body.project_id),
        service.ExportView(body.grain, body.period, body.start, body.end),
        body.format,
        body.time_zone,
        service.Marks(body.decimal_mark, body.group_mark),
    )


@exports_router.get("", response_model=list[ReportExportRead])
def list_exports(user: Member, connection: Connection) -> list[ReportExportRead]:
    return service.list_exports(connection, current_scope(), user)


@exports_router.get("/{id}", response_model=ReportExportRead)
def read_export(id: UUID, user: Member, connection: Connection) -> ReportExportRead:
    return service.get_export(connection, current_scope(), user, id)


@exports_router.post("/{id}/cancel", status_code=202, response_model=ReportExportRead)
def cancel_export(id: UUID, user: Member, connection: Connection) -> ReportExportRead:
    return service.cancel_export(connection, current_scope(), user, id)


@exports_router.get(
    "/{id}/file",
    response_class=Response,
    responses={200: {"content": {"text/html": {}, "application/pdf": {}, XLSX_TYPE: {}}}},
)
def download_export(
    id: UUID, request: Request, user: Member, connection: Connection, storage: StoragePort
) -> Response:
    row = service.get_export(connection, current_scope(), user, id)
    # A deleted unit or project raises 404 here, as the report itself would.
    target = values_target(
        connection,
        unit_id=row.target.id if row.target.kind == "unit" else None,
        project_id=row.target.id if row.target.kind == "project" else None,
    )
    file = service.open_export(
        connection,
        current_scope(),
        user,
        id,
        can_view=lambda _: permits(request, "report.view", target),
        storage=storage,
    )
    return _download(file)
