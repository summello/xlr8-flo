"""Parse and authorize warehouse operations."""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, permits, require, require_granted
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import current_scope
from flo.modules.assets.schemas import (
    AssignmentCreate,
    AssignmentPage,
    AssignmentRead,
    CountApprove,
    CountCreate,
    CountPage,
    CountRead,
    CountReject,
    CountStatus,
    DisposalCreate,
    LineageRow,
    LocationCreate,
    LocationPatch,
    MovementPage,
    MovementRead,
    ReceiptCreate,
    ReturnCreate,
    StockPage,
    TransferCreate,
    TransferRead,
    WarehouseCreate,
    WarehousePage,
    WarehousePatch,
    WarehouseRead,
    WarehouseValuation,
)
from flo.modules.assets.service import StockService, WarehouseService
from flo.modules.identity.models import AuthorizationContext, AuthorizationTarget, ScopeType
from flo.modules.org.service import OrgService

router = APIRouter(prefix="/api/v1/warehouses", tags=["warehouses"])


def _unit(unit_id: UUID) -> TargetProtocol:
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit_id))


def create_target(body: WarehouseCreate, connection: Connection) -> TargetProtocol:
    # 404 for a foreign unit, before authorization
    return _unit(OrgService(connection, current_scope()).get_unit(body.unit_id).id)


def warehouse_target(id: UUID, connection: Connection) -> TargetProtocol:
    return _unit(WarehouseService(connection, current_scope()).unit_of(id))


CreateContext = Annotated[AuthorizationContext, Depends(require("asset.create", create_target))]
ReadContext = Annotated[AuthorizationContext, Depends(require("asset.view", warehouse_target))]
EditContext = Annotated[AuthorizationContext, Depends(require("asset.edit", warehouse_target))]
ApproveContext = Annotated[
    AuthorizationContext, Depends(require("stock.adjust.approve", warehouse_target))
]
ListScopes = Annotated[GrantedScopes, Depends(require_granted("asset.view"))]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _etag(response: Response, warehouse: WarehouseRead) -> WarehouseRead:
    response.headers["ETag"] = f'"{warehouse.row_version}"'
    return warehouse


@router.post("", status_code=201, response_model=WarehouseRead)
def create_warehouse(
    body: WarehouseCreate, context: CreateContext, connection: Connection, response: Response
) -> WarehouseRead:
    return _etag(
        response, WarehouseService(connection, current_scope(), context.user_id).create(body)
    )


@router.get("", response_model=WarehousePage)
def list_warehouses(
    granted: ListScopes,
    connection: Connection,
    unit_id: UUID | None = None,
    active: bool | None = None,
    q: str = "",
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> WarehousePage:
    return WarehouseService(connection, current_scope(), granted.user_id).list(
        granted, unit_id=unit_id, active=active, q=q, cursor=cursor, page_size=page_size
    )


@router.get("/{id}", response_model=WarehouseRead)
def get_warehouse(
    id: UUID, context: ReadContext, connection: Connection, response: Response
) -> WarehouseRead:
    return _etag(response, WarehouseService(connection, current_scope(), context.user_id).get(id))


@router.patch("/{id}", response_model=WarehouseRead)
def patch_warehouse(
    id: UUID,
    body: WarehousePatch,
    context: EditContext,
    connection: Connection,
    response: Response,
    version: IfMatch = None,
) -> WarehouseRead:
    return _etag(
        response,
        WarehouseService(connection, current_scope(), context.user_id).update(id, body, version),
    )


@router.post("/{id}/locations", status_code=201, response_model=WarehouseRead)
def add_location(
    id: UUID,
    body: LocationCreate,
    context: EditContext,
    connection: Connection,
    response: Response,
    version: IfMatch = None,
) -> WarehouseRead:
    return _etag(
        response,
        WarehouseService(connection, current_scope(), context.user_id).add_location(
            id, body, version
        ),
    )


@router.patch("/{id}/locations/{location_id}", response_model=WarehouseRead)
def patch_location(
    id: UUID,
    location_id: UUID,
    body: LocationPatch,
    context: EditContext,
    connection: Connection,
    response: Response,
    version: IfMatch = None,
) -> WarehouseRead:
    return _etag(
        response,
        WarehouseService(connection, current_scope(), context.user_id).update_location(
            id, location_id, body, version
        ),
    )


@router.post("/{id}/stock/receipts", status_code=201, response_model=MovementRead)
def receive_stock(
    id: UUID, body: ReceiptCreate, context: EditContext, connection: Connection
) -> MovementRead:
    return StockService(connection, current_scope(), context.user_id).receive(id, body)


@router.post("/{id}/stock/transfers", status_code=201, response_model=TransferRead)
def transfer_stock(
    id: UUID, body: TransferCreate, context: EditContext, connection: Connection
) -> TransferRead:
    return StockService(connection, current_scope(), context.user_id).transfer(id, body)


@router.post("/{id}/stock/disposals", status_code=201, response_model=MovementRead)
def dispose_stock(
    id: UUID, body: DisposalCreate, context: EditContext, connection: Connection
) -> MovementRead:
    return StockService(connection, current_scope(), context.user_id).dispose(id, body)


@router.get("/{id}/stock", response_model=StockPage)
def list_stock(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    q: str = "",
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> StockPage:
    return StockService(connection, current_scope(), context.user_id).stock(
        id, q=q, cursor=cursor, page_size=page_size
    )


@router.get("/{id}/stock/valuation", response_model=WarehouseValuation)
def stock_valuation(id: UUID, context: ReadContext, connection: Connection) -> WarehouseValuation:
    return StockService(connection, current_scope(), context.user_id).valuation(id)


@router.get("/{id}/stock/movements", response_model=MovementPage)
def list_movements(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    item_id: UUID | None = None,
    kind: str | None = None,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> MovementPage:
    return StockService(connection, current_scope(), context.user_id).movements(
        id, item_id=item_id, kind=kind, cursor=cursor, page_size=page_size
    )


@router.post("/{id}/stock/assignments", status_code=201, response_model=AssignmentRead)
def assign_stock(
    id: UUID,
    body: AssignmentCreate,
    context: EditContext,
    connection: Connection,
    request: Request,
) -> AssignmentRead:
    # only a body naming origins needs the override permission, so `require` cannot express it
    if body.origins is not None and not permits(
        request, "asset.fifo_override", cast(TargetProtocol, context.target)
    ):
        raise ProblemError(ErrorCode.FORBIDDEN)
    return StockService(connection, current_scope(), context.user_id).assign(id, body)


@router.post("/{id}/stock/returns", status_code=201, response_model=MovementRead)
def return_stock(
    id: UUID, body: ReturnCreate, context: EditContext, connection: Connection
) -> MovementRead:
    return StockService(connection, current_scope(), context.user_id).give_back(id, body)


@router.get("/{id}/stock/assignments", response_model=AssignmentPage)
def list_assignments(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    item_id: UUID | None = None,
    project_id: UUID | None = None,
    custodian_id: UUID | None = None,
    still_open: Annotated[bool | None, Query(alias="open")] = None,
    override: bool | None = None,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> AssignmentPage:
    return StockService(connection, current_scope(), context.user_id).assignments(
        id,
        item_id=item_id,
        project_id=project_id,
        custodian_id=custodian_id,
        still_open=still_open,
        override=override,
        cursor=cursor,
        page_size=page_size,
    )


@router.get("/{id}/stock/movements/{movement_id}/lineage", response_model=list[LineageRow])
def movement_lineage(
    id: UUID, movement_id: UUID, context: ReadContext, connection: Connection
) -> list[LineageRow]:
    return StockService(connection, current_scope(), context.user_id).lineage(id, movement_id)


@router.post("/{id}/stock/counts", status_code=201, response_model=CountRead)
def count_stock(
    id: UUID, body: CountCreate, context: EditContext, connection: Connection
) -> CountRead:
    return StockService(connection, current_scope(), context.user_id).count(id, body)


@router.post("/{id}/stock/counts/{count_id}/approve", response_model=CountRead)
def approve_stock_count(
    id: UUID, count_id: UUID, body: CountApprove, context: ApproveContext, connection: Connection
) -> CountRead:
    return StockService(connection, current_scope(), context.user_id).approve_count(
        id, count_id, body
    )


@router.post("/{id}/stock/counts/{count_id}/reject", response_model=CountRead)
def reject_stock_count(
    id: UUID, count_id: UUID, body: CountReject, context: ApproveContext, connection: Connection
) -> CountRead:
    return StockService(connection, current_scope(), context.user_id).reject_count(
        id, count_id, body
    )


@router.get("/{id}/stock/counts", response_model=CountPage)
def list_stock_counts(
    id: UUID,
    context: ReadContext,
    connection: Connection,
    status: CountStatus | None = None,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> CountPage:
    return StockService(connection, current_scope(), context.user_id).counts(
        id, status=status, cursor=cursor, page_size=page_size
    )


@router.get("/{id}/stock/counts/{count_id}", response_model=CountRead)
def get_stock_count(
    id: UUID, count_id: UUID, context: ReadContext, connection: Connection
) -> CountRead:
    return StockService(connection, current_scope(), context.user_id).get_count(id, count_id)
