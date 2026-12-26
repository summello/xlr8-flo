"""Parse and authorize project budget commands and ledger reads."""

import asyncio
from datetime import date
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AfterValidator, ValidationError

from flo.api.admin_users import deleted_visible, organization_target
from flo.api.collaboration import HashLookup, StoragePort
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, permits, require, require_granted
from flo.kernel.multipart import read_multipart
from flo.kernel.tenancy.context import current_scope
from flo.kernel.throttle import UPLOADS, per_identity
from flo.modules.budget.models import LedgerBucket, LedgerType
from flo.modules.budget.reconcile import (
    DriftPage,
    ReconcileStatus,
    reconciliation_drift,
    reconciliation_status,
)
from flo.modules.budget.schemas import (
    AdjustmentCreate,
    AggregateRead,
    AllocationCreate,
    BalanceQueryRead,
    BudgetChangeRequestRead,
    LedgerPage,
    ManualActualCreate,
    ManualActualRead,
    ManualActualReverse,
    PoolEntryRead,
    PoolFundingCreate,
    PoolRead,
    ReconciliationRead,
    TransferCreate,
)
from flo.modules.budget.service import (
    BudgetSummary,
    aggregate_balance,
    balance_query,
    budget_summary,
    create_manual_actual,
    delete_request,
    fund_pool,
    get_manual_actual,
    get_request,
    ledger_query,
    manual_actual_target,
    read_pool,
    request_change,
    reverse_manual_actual,
)
from flo.modules.collaboration.scan_rules import MAX_FILE_BYTES
from flo.modules.collaboration.service import CollaborationService
from flo.modules.identity.models import AuthorizationContext, AuthorizationTarget, ScopeType
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing.service import order_cancelled

router = APIRouter(tags=["budget"])


def project_target(project_id: UUID, connection: Connection) -> TargetProtocol:
    project = ProjectService(connection, current_scope()).get(project_id)
    return cast(
        TargetProtocol, AuthorizationTarget(ScopeType.PROJECT, project.id, "project", project.id)
    )


AllocateContext = Annotated[
    AuthorizationContext, Depends(require("budget.allocate", project_target))
]
ReadContext = Annotated[AuthorizationContext, Depends(require("ledger.read", project_target))]
AdjustContext = Annotated[AuthorizationContext, Depends(require("budget.adjust", project_target))]


def _client_key(value: str) -> str:
    # bcr:/req:/ma: are server-built ledger posting keys; a client key there could pre-empt one.
    if value.startswith(("bcr:", "req:", "ma:")):
        raise ValueError("Idempotency-Key prefixes bcr:, req: and ma: are reserved")
    return value


Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1), AfterValidator(_client_key)]


@router.post(
    "/api/v1/projects/{project_id}/budget/allocations",
    status_code=202,
    response_model=BudgetChangeRequestRead,
)
def allocate_budget(
    request: Request,
    project_id: UUID,
    body: AllocationCreate,
    context: AllocateContext,
    connection: Connection,
    idempotency_key: Key,
) -> BudgetChangeRequestRead:
    return request_change(
        connection,
        current_scope(),
        project_id,
        body,
        context.user_id,
        idempotency_key,
        permitted_at=lambda node_id: permits(
            request, "budget.allocate", project_target(node_id, connection)
        ),
    )


@router.post(
    "/api/v1/projects/{project_id}/budget/adjustments",
    status_code=202,
    response_model=BudgetChangeRequestRead,
)
def adjust_budget(
    project_id: UUID,
    body: AdjustmentCreate,
    context: AdjustContext,
    connection: Connection,
    idempotency_key: Key,
) -> BudgetChangeRequestRead:
    return request_change(
        connection, current_scope(), project_id, body, context.user_id, idempotency_key
    )


class BalanceParameters:
    def __init__(
        self,
        period: Literal["mtd", "qtd", "ytd", "fiscal_year", "life", "range"] = "life",
        as_of: date | None = None,
        start: Annotated[date | None, Query(alias="from")] = None,
        end: Annotated[date | None, Query(alias="to")] = None,
    ) -> None:
        self.period, self.as_of, self.start, self.end = period, as_of, start, end


@router.get("/api/v1/projects/{project_id}/balance", response_model=BalanceQueryRead)
def read_balance(
    project_id: UUID,
    context: ReadContext,
    connection: Connection,
    params: Annotated[BalanceParameters, Depends()],
) -> BalanceQueryRead:
    return cast(
        BalanceQueryRead,
        balance_query(
            connection,
            current_scope(),
            project_id,
            params.period,
            params.as_of,
            params.start,
            params.end,
        ),
    )


@router.get("/api/v1/projects/{project_id}/balance/reconcile", response_model=ReconciliationRead)
def reconcile_balance(
    project_id: UUID,
    context: ReadContext,
    connection: Connection,
    params: Annotated[BalanceParameters, Depends()],
) -> ReconciliationRead:
    return cast(
        ReconciliationRead,
        balance_query(
            connection,
            current_scope(),
            project_id,
            params.period,
            params.as_of,
            params.start,
            params.end,
            reconcile=True,
        ),
    )


@router.get("/api/v1/projects/{project_id}/ledger", response_model=LedgerPage)
def read_ledger(
    project_id: UUID,
    context: ReadContext,
    connection: Connection,
    bucket: LedgerBucket | None = None,
    entry_type: LedgerType | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
    source_type: Literal["requisition", "purchase_order", "manual", "transfer", "import", "system"]
    | None = None,
    source_id: UUID | None = None,
) -> LedgerPage:
    return ledger_query(
        connection,
        current_scope(),
        project_id,
        bucket,
        entry_type,
        start,
        end,
        cursor,
        page_size,
        source_type=source_type,
        source_id=source_id,
    )


def giving_target(body: TransferCreate, connection: Connection) -> TargetProtocol:
    return project_target(body.from_project_id, connection)


def receiving_target(body: TransferCreate, connection: Connection) -> TargetProtocol:
    return project_target(body.to_project_id, connection)


GivingContext = Annotated[AuthorizationContext, Depends(require("budget.transfer", giving_target))]
ReceivingContext = Annotated[
    AuthorizationContext, Depends(require("budget.transfer", receiving_target))
]


@router.post(
    "/api/v1/budget/transfers",
    status_code=202,
    response_model=BudgetChangeRequestRead,
)
def transfer_budget(
    body: TransferCreate,
    context: GivingContext,
    receiving_context: ReceivingContext,
    connection: Connection,
    idempotency_key: Key,
) -> BudgetChangeRequestRead:
    return request_change(
        connection, current_scope(), body.from_project_id, body, context.user_id, idempotency_key
    )


@router.get("/api/v1/projects/{project_id}/balance/aggregate", response_model=AggregateRead)
def read_aggregate(
    project_id: UUID,
    context: ReadContext,
    connection: Connection,
    params: Annotated[BalanceParameters, Depends()],
    granted: Annotated[GrantedScopes, Depends(require_granted("ledger.read"))],
) -> AggregateRead:
    return aggregate_balance(
        connection,
        current_scope(),
        project_id,
        params.period,
        params.as_of,
        params.start,
        params.end,
        granted=granted,
    )


OrganizationLedgerContext = Annotated[
    AuthorizationContext, Depends(require("ledger.read", organization_target))
]


@router.get("/api/v1/budget/reconciliation/status", response_model=ReconcileStatus)
def read_reconciliation_status(
    context: OrganizationLedgerContext,
    connection: Connection,
) -> ReconcileStatus:
    return reconciliation_status(connection, current_scope())


@router.get("/api/v1/budget/reconciliation/drift", response_model=DriftPage)
def read_reconciliation_drift(
    context: OrganizationLedgerContext,
    connection: Connection,
    run_id: UUID,
    cursor: UUID | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> DriftPage:
    return reconciliation_drift(connection, current_scope(), run_id, cursor, page_size)


def summary_target(connection: Connection, unit_id: UUID | None = None) -> TargetProtocol:
    if unit_id is None:
        return organization_target()
    unit = OrgService(connection, current_scope()).get_unit(unit_id)
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit.id))


@router.get("/api/v1/budget/summary", response_model=BudgetSummary)
def read_budget_summary(
    context: Annotated[AuthorizationContext, Depends(require("ledger.read", summary_target))],
    connection: Connection,
    granted: Annotated[GrantedScopes, Depends(require_granted("ledger.read"))],
    unit_id: UUID | None = None,
) -> BudgetSummary:
    return budget_summary(connection, current_scope(), unit_id, granted=granted)


def change_request_target(
    id: UUID, connection: Connection, include_deleted: bool = False
) -> TargetProtocol:
    row = get_request(connection, current_scope(), id, include_deleted=include_deleted)
    return project_target(row.project_id, connection)


@router.get("/api/v1/budget/change-requests/{id}", response_model=BudgetChangeRequestRead)
def read_change_request(
    id: UUID,
    connection: Connection,
    context: Annotated[
        AuthorizationContext, Depends(require("ledger.read", change_request_target))
    ],
    request: Request,
    include_deleted: bool = False,
) -> BudgetChangeRequestRead:
    return get_request(
        connection,
        current_scope(),
        id,
        include_deleted=deleted_visible(request, include_deleted),
    )


@router.delete("/api/v1/budget/change-requests/{id}", status_code=204)
def delete_change_request(
    id: UUID,
    connection: Connection,
    context: Annotated[
        AuthorizationContext, Depends(require("budget.adjust", change_request_target))
    ],
) -> Response:
    delete_request(connection, current_scope(), id)
    return Response(status_code=204)


MANUAL_ACTUAL_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file", "payload"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "payload": {
                            "type": "string",
                            "description": "ManualActualCreate as JSON.",
                        },
                    },
                }
            }
        },
    }
}

ActualPostContext = Annotated[
    AuthorizationContext, Depends(require("budget.actual.post", project_target))
]


@router.post(
    "/api/v1/projects/{project_id}/budget/actuals",
    status_code=201,
    dependencies=[Depends(per_identity(UPLOADS))],
    response_model=ManualActualRead,
    openapi_extra=MANUAL_ACTUAL_SCHEMA,
)
async def post_manual_actual(
    request: Request,
    project_id: UUID,
    context: ActualPostContext,
    connection: Connection,
    storage: StoragePort,
    reputation: HashLookup,
    idempotency_key: Key,
) -> ManualActualRead:
    file = await read_multipart(
        request,
        text_fields={"payload": 4000},
        required=frozenset({"payload"}),
        max_file_bytes=MAX_FILE_BYTES,
    )
    try:
        body = ManualActualCreate.model_validate_json(file.text["payload"])
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from None
    collaboration = CollaborationService(
        connection, current_scope(), context.user_id, storage, reputation=reputation
    )
    # The lookup runs here, before create_manual_actual opens its transaction (no row held).
    answer = await asyncio.to_thread(collaboration.reputation_answer, file)
    # Off the loop: the plan lock may wait for a request whose commit needs the loop.
    return await asyncio.to_thread(
        create_manual_actual,
        connection,
        current_scope(),
        project_id,
        body,
        context.user_id,
        idempotency_key,
        file.checksum,
        lambda id: collaboration.upload(request, "manual_actual", id, file, answer=answer),
    )


def actual_target(id: UUID, connection: Connection) -> TargetProtocol:
    return manual_actual_target(connection, current_scope(), id)


@router.get("/api/v1/budget/manual-actuals/{id}", response_model=ManualActualRead)
def read_manual_actual(
    id: UUID,
    connection: Connection,
    context: Annotated[AuthorizationContext, Depends(require("ledger.read", actual_target))],
) -> ManualActualRead:
    return get_manual_actual(connection, current_scope(), id)


@router.post(
    "/api/v1/budget/manual-actuals/{id}/reversal",
    status_code=201,
    response_model=ManualActualRead,
)
def reverse_manual_actual_route(
    id: UUID,
    body: ManualActualReverse,
    connection: Connection,
    context: Annotated[AuthorizationContext, Depends(require("budget.actual.post", actual_target))],
    idempotency_key: Key,
) -> ManualActualRead:
    return reverse_manual_actual(
        connection,
        current_scope(),
        id,
        body,
        context.user_id,
        lambda source_type, source_id: order_cancelled(
            connection, current_scope(), source_type, source_id
        ),
    )


@router.get("/api/v1/budget/pool", response_model=PoolRead)
def read_budget_pool(
    context: Annotated[AuthorizationContext, Depends(require("budget.view", organization_target))],
    connection: Connection,
) -> PoolRead:
    return read_pool(connection, current_scope())


@router.post("/api/v1/budget/pool/funding", status_code=201, response_model=PoolEntryRead)
def fund_budget_pool(
    body: PoolFundingCreate,
    context: Annotated[
        AuthorizationContext, Depends(require("budget.allocate", organization_target))
    ],
    connection: Connection,
    idempotency_key: Key,
) -> PoolEntryRead:
    return fund_pool(connection, current_scope(), body, context.user_id, idempotency_key)
