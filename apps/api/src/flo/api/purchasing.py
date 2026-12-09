"""Parse and authorize purchase order drafts built from awarded lines (E13-S01)."""

from typing import Annotated, cast
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from flo.api.admin_users import organization_target
from flo.api.auth import get_auth_settings
from flo.api.document_types import po_write
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, permits, require, require_granted
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import current_scope
from flo.modules.identity.models import AuthorizationContext, AuthorizationTarget, ScopeType
from flo.modules.org.schemas import OrgAddressRead
from flo.modules.purchasing.cancel import cancel, cancel_preview, reduce
from flo.modules.purchasing.changes import ChangeService
from flo.modules.purchasing.issue import issue
from flo.modules.purchasing.pdf import VendorCopyRead, filename, frozen, pdf_for
from flo.modules.purchasing.schemas import (
    AwardedLinesRead,
    PoAttachmentRead,
    PoAttachmentVendorFacing,
    PoBaseConversionRead,
    PoBudgetSummaryRead,
    PoCancelCreate,
    PoCancelPreviewRead,
    PoCancelRead,
    PoChangeCreate,
    PoChangePatch,
    PoChangeRead,
    PoCreate,
    PoHistoryRead,
    PoIssue,
    PoPage,
    PoPatch,
    PoRead,
    PoReduceCreate,
    PoTab,
    PoTransmissionRead,
    PoVersionRead,
    PurchaseOrderTransitionCreate,
    SendingDomainRead,
    SuppressionDelete,
    SuppressionPage,
    TransmissionResend,
)
from flo.modules.purchasing.service import PurchaseOrderService
from flo.modules.purchasing.transmission import (
    list_suppressions,
    list_transmissions,
    remove_suppression,
    request_domain_check,
    resend,
    sending_domain,
    vendor_copy,
)

router = APIRouter(prefix="/api/v1/purchase-orders", tags=["purchasing"])
suppressions_router = APIRouter(prefix="/api/v1/admin/email-suppressions", tags=["administration"])
sending_domain_router = APIRouter(prefix="/api/v1/admin/sending-domain", tags=["administration"])


def _unit(unit_id: UUID) -> TargetProtocol:
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit_id, "org_unit", unit_id))


def po_target(id: UUID, connection: Connection) -> TargetProtocol:
    """The PO's unit; a foreign, deleted or unknown id is a 404 before any permission."""
    return _unit(PurchaseOrderService(connection, current_scope()).unit_of(id))


def award_target(award_id: UUID, connection: Connection) -> TargetProtocol:
    """The award's RFQ unit (query parameter)."""
    return _unit(PurchaseOrderService(connection, current_scope()).award_unit(award_id))


def create_target(body: PoCreate, connection: Connection) -> TargetProtocol:
    return award_target(body.award_id, connection)


ViewContext = Annotated[AuthorizationContext, Depends(require("purchase_order.view", po_target))]
AwardViewContext = Annotated[
    AuthorizationContext, Depends(require("purchase_order.view", award_target))
]
CreateContext = Annotated[
    AuthorizationContext, Depends(require("purchase_order.create", create_target))
]
IssueContext = Annotated[AuthorizationContext, Depends(require("purchase_order.issue", po_target))]
CloseContext = Annotated[AuthorizationContext, Depends(require("purchase_order.close", po_target))]
EditContext = Annotated[AuthorizationContext, Depends(require("purchase_order.create", po_target))]
AmendContext = Annotated[AuthorizationContext, Depends(require("purchase_order.amend", po_target))]
ListScopes = Annotated[GrantedScopes, Depends(require_granted("purchase_order.view"))]


def _etag[T: (PoRead, PoCancelRead, PoChangeRead)](po: T, response: Response) -> T:
    response.headers["ETag"] = f'"{po.version}"'
    return po


@router.get("", response_model=PoPage)
def list_purchase_orders(
    granted: ListScopes,
    connection: Connection,
    tab: PoTab = "all",
    cursor: str | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> PoPage:
    return PurchaseOrderService(connection, current_scope(), granted.user_id).list_orders(
        granted, tab, cursor, q=q
    )


@router.get("/awarded-lines", response_model=AwardedLinesRead)
def awarded_lines(
    award_id: UUID,
    context: AwardViewContext,
    connection: Connection,
    request: Request,
    vendor_id: Annotated[UUID | None, Query()] = None,
) -> AwardedLinesRead:
    can_override = permits(request, "rfq.approve", award_target(award_id, connection))
    return PurchaseOrderService(connection, current_scope(), context.user_id).awarded(
        award_id, vendor_id, can_override
    )


@router.post("", status_code=201, response_model=PoRead)
def create_purchase_order(
    body: PoCreate,
    context: CreateContext,
    connection: Connection,
    settings: Annotated[Settings, Depends(get_auth_settings)],
    request: Request,
    response: Response,
) -> PoRead:
    can_override = permits(request, "rfq.approve", award_target(body.award_id, connection))
    po = PurchaseOrderService(connection, current_scope(), context.user_id, settings).create(
        body, can_override
    )
    return _etag(po, response)


@router.get("/{id}", response_model=PoRead)
def get_purchase_order(
    id: UUID, context: ViewContext, connection: Connection, request: Request, response: Response
) -> PoRead:
    service = PurchaseOrderService(connection, current_scope(), context.user_id)
    unit = po_target(id, connection)
    held = {
        f"purchase_order.{p}"
        for p in ("create", "amend", "issue", "close")
        if permits(request, f"purchase_order.{p}", unit)
    }
    vendor = permits(request, "vendor.view", organization_target())
    return _etag(service.with_access(service.get(id), held, vendor), response)


@router.get("/{id}/versions", response_model=list[PoVersionRead])
def po_versions(id: UUID, context: ViewContext, connection: Connection) -> list[PoVersionRead]:
    return PurchaseOrderService(connection, current_scope(), context.user_id).versions(id)


@router.get("/{id}/history", response_model=PoHistoryRead)
def po_history(id: UUID, context: ViewContext, connection: Connection) -> PoHistoryRead:
    return PurchaseOrderService(connection, current_scope(), context.user_id).history(id)


@router.get("/{id}/base-conversions", response_model=list[PoBaseConversionRead])
def po_base_conversions(
    id: UUID, context: ViewContext, connection: Connection
) -> list[PoBaseConversionRead]:
    return PurchaseOrderService(connection, current_scope(), context.user_id).base_conversions(id)


@router.get("/{id}/budget-summary", response_model=PoBudgetSummaryRead)
def po_budget_summary(
    id: UUID, context: ViewContext, connection: Connection, request: Request
) -> PoBudgetSummaryRead:
    """Budget figures need `ledger.read` on every project of the lines: all or a 403."""
    service = PurchaseOrderService(connection, current_scope(), context.user_id)
    for project_id in service.budget_projects(id):  # 409 `superseded` before any figure
        target = cast(
            TargetProtocol,
            AuthorizationTarget(ScopeType.PROJECT, project_id, "project", project_id),
        )
        if not permits(request, "ledger.read", target):
            raise ProblemError(ErrorCode.FORBIDDEN)
    return service.budget_summary(id)


@router.get("/{id}/ship-to-options", response_model=list[OrgAddressRead])
def po_ship_to_options(
    id: UUID, context: EditContext, connection: Connection
) -> list[OrgAddressRead]:
    return PurchaseOrderService(connection, current_scope(), context.user_id).ship_to_options(id)


@router.patch("/{id}", response_model=PoRead)
def patch_purchase_order(
    id: UUID,
    body: PoPatch,
    context: EditContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoRead:
    po = PurchaseOrderService(connection, current_scope(), context.user_id).update(
        id, body, version
    )
    return _etag(po, response)


@router.delete("/{id}", status_code=204)
def delete_purchase_order(
    id: UUID,
    context: EditContext,
    connection: Connection,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> Response:
    PurchaseOrderService(connection, current_scope(), context.user_id).delete(id, version)
    return Response(status_code=204)


@router.post("/{id}/transitions", response_model=PoRead)
def transition_purchase_order(
    id: UUID,
    body: PurchaseOrderTransitionCreate,
    context: CloseContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoRead:
    po = PurchaseOrderService(connection, current_scope(), context.user_id).close(id, body, version)
    return _etag(po, response)


@router.post("/{id}/submit", response_model=PoRead)
def submit_purchase_order(
    id: UUID, context: EditContext, connection: Connection, response: Response
) -> PoRead:
    return _etag(
        PurchaseOrderService(connection, current_scope(), context.user_id).submit(id), response
    )


@router.post("/{id}/withdraw", response_model=PoRead)
def withdraw_purchase_order(
    id: UUID, context: EditContext, connection: Connection, response: Response
) -> PoRead:
    return _etag(
        PurchaseOrderService(connection, current_scope(), context.user_id).withdraw(id), response
    )


@router.post("/{id}/issue", response_model=PoRead)
def issue_purchase_order(
    id: UUID,
    context: IssueContext,
    connection: Connection,
    response: Response,
    settings: Annotated[Settings, Depends(get_auth_settings)],
    version: Annotated[str | None, Header(alias="If-Match")] = None,
    body: PoIssue | None = None,
) -> PoRead:
    return _etag(
        issue(
            connection,
            current_scope(),
            id,
            context.user_id,
            version,
            settings=settings,
            send_email=body.send_email if body else True,
        ),
        response,
    )


@router.post("/{id}/cancel", response_model=PoCancelRead)
def cancel_purchase_order(
    id: UUID,
    body: PoCancelCreate,
    context: AmendContext,
    connection: Connection,
    response: Response,
    settings: Annotated[Settings, Depends(get_auth_settings)],
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoCancelRead:
    return _etag(
        cancel(connection, current_scope(), id, context.user_id, version, body, settings=settings),
        response,
    )


@router.get("/{id}/cancel-preview", response_model=PoCancelPreviewRead)
def cancel_preview_route(
    id: UUID, context: AmendContext, connection: Connection
) -> PoCancelPreviewRead:
    return cancel_preview(connection, current_scope(), id, context.user_id)


@router.post("/{id}/reduce", status_code=201, response_model=PoChangeRead)
def reduce_purchase_order(
    id: UUID,
    body: PoReduceCreate,
    context: AmendContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoChangeRead:
    return _etag(reduce(connection, current_scope(), id, context.user_id, version, body), response)


# -- change orders (E13-S06): an issued order changes only by a numbered change order ----------


@router.post("/{id}/changes", status_code=201, response_model=PoChangeRead)
def create_change(
    id: UUID,
    body: PoChangeCreate,
    context: AmendContext,
    connection: Connection,
    response: Response,
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).create(id, body)
    return _etag(change, response)


@router.get("/{id}/changes", response_model=list[PoChangeRead])
def list_changes(id: UUID, context: ViewContext, connection: Connection) -> list[PoChangeRead]:
    return ChangeService(connection, current_scope(), context.user_id).list_changes(id)


@router.get("/{id}/changes/{number}", response_model=PoChangeRead)
def get_change(
    id: UUID, number: int, context: ViewContext, connection: Connection, response: Response
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).get(id, number)
    return _etag(change, response)


@router.patch("/{id}/changes/{number}", response_model=PoChangeRead)
def patch_change(
    id: UUID,
    number: int,
    body: PoChangePatch,
    context: AmendContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).update(
        id, number, body, version
    )
    return _etag(change, response)


@router.post("/{id}/changes/{number}/submit", response_model=PoChangeRead)
def submit_change(
    id: UUID,
    number: int,
    context: AmendContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).submit(id, number, version)
    return _etag(change, response)


@router.post("/{id}/changes/{number}/withdraw", response_model=PoChangeRead)
def withdraw_change(
    id: UUID,
    number: int,
    context: AmendContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).withdraw(
        id, number, version
    )
    return _etag(change, response)


@router.post("/{id}/changes/{number}/apply", response_model=PoChangeRead)
def apply_change(
    id: UUID,
    number: int,
    context: AmendContext,
    connection: Connection,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PoChangeRead:
    change = ChangeService(connection, current_scope(), context.user_id).apply(id, number, version)
    return _etag(change, response)


@router.get(
    "/{id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def po_pdf(id: UUID, context: ViewContext, connection: Connection) -> Response:
    scope = current_scope()
    data = pdf_for(connection, scope, id)
    return Response(
        data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "inline; filename*=UTF-8''"
            + quote(filename(frozen(connection, scope, id).copy), safe=""),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/{id}/vendor-copy", response_model=VendorCopyRead)
def po_vendor_copy(
    id: UUID,
    context: ViewContext,
    connection: Connection,
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> VendorCopyRead:
    return vendor_copy(connection, current_scope(), id, settings)


@router.get("/{id}/transmissions", response_model=list[PoTransmissionRead])
def po_transmissions(
    id: UUID, context: ViewContext, connection: Connection
) -> list[PoTransmissionRead]:
    return list_transmissions(connection, current_scope(), id)


@router.post("/{id}/transmissions/resend", response_model=list[PoTransmissionRead])
def resend_po_transmission(
    id: UUID, body: TransmissionResend, context: IssueContext, connection: Connection
) -> list[PoTransmissionRead]:
    return resend(connection, current_scope(), context.user_id, id, body.contact_ids)


@router.get("/{id}/attachments", response_model=list[PoAttachmentRead])
def po_attachments(
    id: UUID, context: ViewContext, connection: Connection
) -> list[PoAttachmentRead]:
    return PurchaseOrderService(connection, current_scope(), context.user_id).attachments(id)


@router.put("/{id}/attachments/{aid}/vendor-facing", response_model=PoAttachmentRead)
def mark_po_attachment(
    id: UUID,
    aid: UUID,
    body: PoAttachmentVendorFacing,
    context: ViewContext,
    connection: Connection,
) -> PoAttachmentRead:
    """Mark a file vendor-facing (intent only: nothing is sent before E19-S04).

    No `If-Match`: the mark is not PO content and `purchase_order.version` is untouched, last
    write wins, every change audited (docs/m2-conventions.md O). No `Idempotency-Key`: the
    middleware keys only POST and DELETE, and PUT of a value is idempotent.
    """
    scope = current_scope()
    po_write(connection, scope, id, context.user_id)
    return PurchaseOrderService(connection, scope, context.user_id).mark_attachment(
        id, aid, body.vendor_facing
    )


@suppressions_router.delete("/{id}", status_code=204)
def delete_email_suppression(
    id: UUID,
    body: SuppressionDelete,
    context: Annotated[
        AuthorizationContext, Depends(require("org.setting.manage", organization_target))
    ],
    connection: Connection,
) -> Response:
    remove_suppression(connection, current_scope(), context.user_id, id, body.reason)
    return Response(status_code=204)


@suppressions_router.get("", response_model=SuppressionPage)
def get_email_suppressions(
    context: Annotated[
        AuthorizationContext, Depends(require("org.setting.manage", organization_target))
    ],
    connection: Connection,
    q: Annotated[str | None, Query(max_length=254)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> SuppressionPage:
    return list_suppressions(connection, current_scope(), q, cursor)


@sending_domain_router.get("", response_model=SendingDomainRead)
def get_sending_domain(
    context: Annotated[
        AuthorizationContext, Depends(require("org.setting.manage", organization_target))
    ],
    connection: Connection,
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> SendingDomainRead:
    return sending_domain(connection, current_scope(), settings)


@sending_domain_router.post("/check", status_code=202, response_model=SendingDomainRead)
def check_sending_domain(
    context: Annotated[
        AuthorizationContext, Depends(require("org.setting.manage", organization_target))
    ],
    connection: Connection,
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> SendingDomainRead:
    return request_domain_check(connection, current_scope(), settings)
