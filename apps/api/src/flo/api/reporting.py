"""Parse and authorize KPI definition and value reads (E15-S01); logic lives in reporting."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from flo.api.admin_users import organization_target
from flo.api.budget import project_target, summary_target
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, require, require_granted
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import current_scope
from flo.modules.budget.service import Period
from flo.modules.identity.models import AuthorizationContext
from flo.modules.reporting import service
from flo.modules.reporting.kpis import REGISTRY, Audience
from flo.modules.reporting.schemas import (
    KpiDefinitionRead,
    KpiScope,
    KpiValueRead,
    SummaryStatus,
)

router = APIRouter(prefix="/api/v1/reporting/kpis", tags=["reporting"])
summaries_router = APIRouter(prefix="/api/v1/reporting/summaries", tags=["reporting"])


def values_target(
    connection: Connection, unit_id: UUID | None = None, project_id: UUID | None = None
) -> TargetProtocol:
    if unit_id is not None and project_id is not None:
        raise ProblemError(ErrorCode.VALIDATION_FAILED, detail="Supply unit_id or project_id.")
    if project_id is not None:
        return project_target(project_id, connection)
    return summary_target(connection, unit_id)


@router.get("/", response_model=list[KpiDefinitionRead])
def list_kpis(
    context: Annotated[AuthorizationContext, Depends(require("report.view", organization_target))],
    audience: Audience | None = None,
) -> list[KpiDefinitionRead]:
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


@summaries_router.get("", response_model=list[SummaryStatus])
def list_summaries(
    context: Annotated[AuthorizationContext, Depends(require("report.view", organization_target))],
    connection: Connection,
) -> list[SummaryStatus]:
    return [service.summary_status(connection, current_scope())]
