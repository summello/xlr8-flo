"""Parse and authorize project operations."""

from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from flo.api.admin_users import deleted_visible, organization_target
from flo.api.auth import get_auth_settings
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, permits, require, require_granted
from flo.kernel.config import Settings
from flo.kernel.tenancy.context import current_scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import start
from flo.modules.customfields.schemas import FieldDefinitionRead
from flo.modules.customfields.service import FormField, grid_fields
from flo.modules.identity.models import AuthorizationContext, AuthorizationTarget, ScopeType
from flo.modules.identity.service import AuthorizationConnection, AuthorizationResolver
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import (
    ChildrenPage,
    Direction,
    MilestoneCreate,
    MilestonePatch,
    MilestoneRead,
    PhaseCreate,
    PhasePatch,
    PhaseRead,
    ProjectCreate,
    ProjectGridValues,
    ProjectGroup,
    ProjectLookupRows,
    ProjectPage,
    ProjectPatch,
    ProjectRead,
    ProjectSort,
    ProjectStatus,
    RiskCreate,
    RiskIndicatorsRead,
    RiskPage,
    RiskPatch,
    RiskRead,
    RiskStatus,
    TransitionAvailable,
    TransitionCreate,
    TreeRead,
)
from flo.modules.projects.service import ProjectService, risk_indicators
from flo.modules.requisitions import codes
from flo.modules.requisitions.schemas import CodeSubstitute

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


def create_target(body: ProjectCreate, connection: Connection) -> TargetProtocol:
    unit = OrgService(connection, current_scope()).get_unit(body.bu_id)
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit.id))


def lookup_target(bu_id: UUID, connection: Connection) -> TargetProtocol:
    unit = OrgService(connection, current_scope()).get_unit(bu_id)  # 404 for a foreign unit
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit.id))


def project_target(
    id: UUID, connection: Connection, *, include_deleted: bool = False
) -> TargetProtocol:
    project = ProjectService(connection, current_scope()).get(id, include_deleted=include_deleted)
    return cast(
        TargetProtocol, AuthorizationTarget(ScopeType.PROJECT, project.id, "project", project.id)
    )


def parent_target(body: ProjectCreate, connection: Connection) -> TargetProtocol:
    if body.parent_id is None:
        return create_target(body, connection)
    project = ProjectService(connection, current_scope()).get(body.parent_id)
    return cast(
        TargetProtocol, AuthorizationTarget(ScopeType.PROJECT, project.id, "project", project.id)
    )


def parent_read(
    body: ProjectCreate,
    request: Request,
    connection: Connection,
) -> None:
    if body.parent_id is not None:
        require("project.read", parent_target)(request, parent_target(body, connection))


CreateContext = Annotated[AuthorizationContext, Depends(require("project.create", create_target))]
ReadContext = Annotated[AuthorizationContext, Depends(require("project.read", project_target))]


def project_bin_target(
    id: UUID, connection: Connection, include_deleted: bool = False
) -> TargetProtocol:
    return project_target(id, connection, include_deleted=include_deleted)


BinReadContext = Annotated[
    AuthorizationContext, Depends(require("project.read", project_bin_target))
]
UpdateContext = Annotated[AuthorizationContext, Depends(require("project.update", project_target))]
SubstituteContext = Annotated[
    AuthorizationContext, Depends(require("master_code.substitute", project_target))
]
ListScopes = Annotated[GrantedScopes, Depends(require_granted("project.read"))]


LookupContext = Annotated[AuthorizationContext, Depends(require("project.create", lookup_target))]


# Registered before "/{id}" so "lookups" is never parsed as a project id.
@router.get("/lookups/{kind}", response_model=ProjectLookupRows)
def lookups(
    kind: Literal["main_projects", "people"],
    bu_id: UUID,
    context: LookupContext,
    connection: Connection,
    request: Request,
    q: str = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> ProjectLookupRows:
    """Options for the Create Project pickers; gated on project.create in the chosen unit."""
    service = ProjectService(connection, current_scope(), context.user_id)
    if kind == "people":
        return ProjectLookupRows(rows=service.lookup_people(q, limit))
    return ProjectLookupRows(
        rows=service.lookup_projects(
            q,
            limit,
            lambda id: permits(
                request,
                "project.read",
                cast(
                    TargetProtocol,
                    AuthorizationTarget(ScopeType.PROJECT, id, "project", id),
                ),
            ),
        )
    )


@router.get("/custom-fields", response_model=list[FormField])
def new_project_custom_fields(
    bu_id: UUID, context: LookupContext, connection: Connection, request: Request
) -> list[FormField]:
    """The custom fields open for a project created in this unit; gated on project.create."""
    target = lookup_target(bu_id, connection)
    return ProjectService(connection, current_scope(), context.user_id).form_fields_new(
        bu_id, lambda code: permits(request, code, target)
    )


@router.post("", status_code=201, response_model=ProjectRead, dependencies=[Depends(parent_read)])
def create_project(
    body: ProjectCreate,
    context: CreateContext,
    connection: Connection,
    request: Request,
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> ProjectRead:
    target = create_target(body, connection)
    return ProjectService(connection, current_scope(), context.user_id, settings).create(
        body, lambda code: permits(request, code, target)
    )


@router.get("", response_model=ProjectPage)
def list_projects(
    request: Request,
    granted: ListScopes,
    connection: Connection,
    group_by: ProjectGroup | None = None,
    q: str = "",
    status: ProjectStatus | None = None,
    bu_id: UUID | None = None,
    sort: ProjectSort = "number",
    direction: Direction = "asc",
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
    cf: Annotated[str | None, Query(max_length=4000)] = None,
) -> ProjectPage:
    return ProjectService(connection, current_scope(), granted.user_id).list(
        cf=cf,
        granted=granted,
        group_by=group_by,
        balances=permits(request, "ledger.read", organization_target()),
        q=q,
        status=status,
        bu_id=bu_id,
        sort=sort,
        direction=direction,
        cursor=cursor,
        page_size=page_size,
    )


# Both registered before "/{id}" so the segment is never parsed as a project id.
@router.get("/custom-field-columns", response_model=list[FieldDefinitionRead])
def project_grid_columns(granted: ListScopes, connection: Connection) -> list[FieldDefinitionRead]:
    return grid_fields(connection, current_scope(), "project") if granted else []


@router.get("/custom-field-values", response_model=ProjectGridValues)
def project_grid_values(
    ids: Annotated[list[UUID], Query(min_length=1, max_length=50)],
    granted: ListScopes,
    connection: Connection,
) -> ProjectGridValues:
    return ProjectService(connection, current_scope(), granted.user_id).grid_values(ids, granted)


@router.get("/{id}", response_model=ProjectRead)
def get_project(
    id: UUID,
    context: BinReadContext,
    connection: Connection,
    request: Request,
    include_deleted: bool = False,
) -> ProjectRead:
    service = ProjectService(connection, current_scope(), context.user_id)
    visible = deleted_visible(request, include_deleted)
    project = service.get(id, include_deleted=visible)
    project.sponsor_ids = service.sponsors(id, include_deleted=visible)
    allowed = project.codes_expired and permits(
        request, "master_code.substitute", project_target(id, connection)
    )
    if allowed:
        allowed = codes.can_substitute_project(connection, current_scope(), id)
    project.can_substitute_codes = bool(allowed)
    project.can_edit = permits(
        request, "project.update", project_target(id, connection, include_deleted=visible)
    )
    return project


@router.patch("/{id}", response_model=ProjectRead)
def patch_project(
    id: UUID,
    body: ProjectPatch,
    context: UpdateContext,
    connection: Connection,
    request: Request,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ProjectRead:
    target = project_target(id, connection)
    return ProjectService(connection, current_scope(), context.user_id).update(
        id, body, version, lambda code: permits(request, code, target)
    )


@router.get("/{id}/custom-fields", response_model=list[FormField])
def project_custom_fields(
    id: UUID, context: ReadContext, connection: Connection, request: Request
) -> list[FormField]:
    target = project_target(id, connection)
    return ProjectService(connection, current_scope(), context.user_id).form_fields(
        id, lambda code: permits(request, code, target)
    )


@router.delete("/{id}", status_code=204)
def delete_project(id: UUID, context: UpdateContext, connection: Connection) -> Response:
    ProjectService(connection, current_scope(), context.user_id).delete(id)
    return Response(status_code=204)


@router.post("/{id}/codes", response_model=ProjectRead)
def substitute_project_codes(
    id: UUID, body: CodeSubstitute, context: SubstituteContext, connection: Connection
) -> ProjectRead:
    codes.substitute_project(
        connection,
        current_scope(),
        context.user_id,
        id,
        body.model_dump(exclude={"reason"}, exclude_none=True),
        body.reason,
    )
    return ProjectService(connection, current_scope(), context.user_id).get(id)


@router.get("/{id}/children", response_model=ChildrenPage)
def project_children(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    granted: Annotated[GrantedScopes, Depends(require_granted("project.read"))],
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> ChildrenPage:
    return ProjectService(connection, current_scope(), context.user_id).children(
        id, cursor, page_size, granted=granted
    )


@router.get("/{id}/tree", response_model=TreeRead)
def project_tree(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    request: Request,
    granted: Annotated[GrantedScopes, Depends(require_granted("project.read"))],
    ledger_granted: Annotated[GrantedScopes, Depends(require_granted("ledger.read"))],
    include: Literal["balances"] | None = None,
    max_depth: Annotated[int, Query(ge=1, le=5)] = 5,
) -> TreeRead:
    if include == "balances":
        require("ledger.read", project_target)(request, project_target(id, connection))
    return ProjectService(connection, current_scope(), context.user_id).tree(
        id, max_depth, include == "balances", granted=granted, ledger_granted=ledger_granted
    )


@router.post("/{id}/transitions", response_model=ProjectRead)
def transition_project(
    id: UUID,
    body: TransitionCreate,
    request: Request,
    context: ReadContext,
    connection: Connection,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ProjectRead:
    target = project_target(id, connection)
    scope = current_scope()
    with tenant_transaction(cast(RlsSession, connection), scope):
        service = ProjectService(connection, scope, context.user_id)
        service.transition(
            id, body, version, lambda permission: permits(request, permission, target)
        )
        if body.to == "approval_pending":
            # Submit exception to R: status and event first; start is last.
            start(
                connection,
                scope,
                document_type="project",
                document_id=id,
                actor_id=context.user_id,
                resolver=AuthorizationResolver(cast(AuthorizationConnection, connection), scope),
            )
        return service.get(id)


@router.get("/{id}/transitions/available", response_model=list[TransitionAvailable])
def available_project_transitions(
    id: UUID,
    request: Request,
    context: ReadContext,
    connection: Connection,
) -> list[TransitionAvailable]:
    target = project_target(id, connection)
    return ProjectService(connection, current_scope(), context.user_id).available_transitions(
        id, lambda permission: permits(request, permission, target)
    )


@router.get("/{id}/phases", response_model=list[PhaseRead])
def list_phases(id: UUID, context: ReadContext, connection: Connection) -> list[PhaseRead]:
    return ProjectService(connection, current_scope(), context.user_id).phases(id)


@router.post("/{id}/phases", status_code=201, response_model=PhaseRead)
def create_phase(
    id: UUID, body: PhaseCreate, context: UpdateContext, connection: Connection
) -> PhaseRead:
    return ProjectService(connection, current_scope(), context.user_id).write_phase(id, body)


@router.patch("/{id}/phases/{phase_id}", response_model=PhaseRead)
def patch_phase(
    id: UUID, phase_id: UUID, body: PhasePatch, context: UpdateContext, connection: Connection
) -> PhaseRead:
    return ProjectService(connection, current_scope(), context.user_id).write_phase(
        id, body, phase_id
    )


@router.get("/{id}/milestones", response_model=list[MilestoneRead])
def list_milestones(id: UUID, context: ReadContext, connection: Connection) -> list[MilestoneRead]:
    return ProjectService(connection, current_scope(), context.user_id).milestones(id)


@router.post("/{id}/milestones", status_code=201, response_model=MilestoneRead)
def create_milestone(
    id: UUID, body: MilestoneCreate, context: UpdateContext, connection: Connection
) -> MilestoneRead:
    return ProjectService(connection, current_scope(), context.user_id).write_milestone(id, body)


@router.patch("/{id}/milestones/{mid}", response_model=MilestoneRead)
def patch_milestone(
    id: UUID, mid: UUID, body: MilestonePatch, context: UpdateContext, connection: Connection
) -> MilestoneRead:
    return ProjectService(connection, current_scope(), context.user_id).write_milestone(
        id, body, mid
    )


@router.post("/{id}/risks", status_code=201, response_model=RiskRead)
def create_risk(
    id: UUID, body: RiskCreate, context: UpdateContext, connection: Connection
) -> RiskRead:
    return ProjectService(connection, current_scope(), context.user_id).risks.write(id, body)


@router.get("/{id}/risks", response_model=RiskPage)
def list_risks(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    status: RiskStatus | None = None,
    min_score: Annotated[int | None, Query(ge=1, le=25)] = None,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> RiskPage:
    return ProjectService(connection, current_scope(), context.user_id).risks.list(
        id, status, min_score, cursor, page_size
    )


@router.patch("/{id}/risks/{risk_id}", response_model=RiskRead)
def patch_risk(
    id: UUID,
    risk_id: UUID,
    body: RiskPatch,
    context: UpdateContext,
    connection: Connection,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> RiskRead:
    return ProjectService(connection, current_scope(), context.user_id).risks.write(
        id, body, risk_id, version
    )


@router.get(
    "/{id}/risk-indicators",
    response_model=RiskIndicatorsRead,
    dependencies=[Depends(require("ledger.read", project_target))],
)
def read_risk_indicators(
    id: UUID, context: ReadContext, connection: Connection
) -> RiskIndicatorsRead:
    return risk_indicators(connection, current_scope(), id)
