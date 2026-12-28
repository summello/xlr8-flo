"""Parse and authorize the Bin (E30-S03)."""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header

from flo.api.org import Connection
from flo.api.projects import project_target
from flo.api.requisitions import requisition_target
from flo.api.workflows import workflow_target
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, require_granted, require_resolved
from flo.kernel.tenancy.context import current_scope
from flo.modules.bin.schemas import BinPage, BinRestore, BinRestored, BinType
from flo.modules.bin.service import BinService
from flo.modules.identity.models import AuthorizationContext

router = APIRouter(prefix="/api/v1/bin", tags=["bin"])


def restore_target(type: BinType, id: UUID, connection: Connection) -> tuple[str, TargetProtocol]:
    """The permission and target of the matching DELETE route; missing or foreign is 404."""
    if type == "requisition":
        return "requisition.edit", requisition_target(id, connection, include_deleted=True)
    if type == "project":
        return "project.update", project_target(id, connection, include_deleted=True)
    return "workflow.manage", workflow_target(id, connection)


RestoreContext = Annotated[AuthorizationContext, Depends(require_resolved(restore_target))]


@router.get("", response_model=BinPage)
def list_bin(
    requisitions: Annotated[GrantedScopes, Depends(require_granted("requisition.edit"))],
    projects: Annotated[GrantedScopes, Depends(require_granted("project.update"))],
    workflows: Annotated[GrantedScopes, Depends(require_granted("workflow.manage"))],
    connection: Connection,
    type: BinType | None = None,
    cursor: str | None = None,
) -> BinPage:
    granted: dict[BinType, GrantedScopes] = {
        "requisition": requisitions,
        "project": projects,
        "workflow_version": workflows,
    }
    if type is not None:
        granted = {type: granted[type]}
    service = BinService(connection, current_scope(), cast(UUID, requisitions.user_id))
    return service.list(granted, cursor)


@router.post("/{type}/{id}/restore", response_model=BinRestored)
def restore(
    type: BinType,
    id: UUID,
    body: BinRestore,
    context: RestoreContext,
    connection: Connection,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> BinRestored:
    return BinService(connection, current_scope(), context.user_id).restore(
        type, id, body.workflow_version, if_match
    )
