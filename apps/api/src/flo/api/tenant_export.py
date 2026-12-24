"""Thin HTTP adapter for the unattended full tenant export (E18-S07, TEN-008, COMP-005)."""

from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from flo.api.admin_users import organization_target
from flo.api.imports import StoragePort
from flo.api.operator import mfa_enrolled
from flo.api.org import Connection
from flo.kernel.authz import require
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import current_scope
from flo.kernel.throttle import TENANT_EXPORTS, per_identity
from flo.modules.identity.models import AuthorizationContext
from flo.modules.ops import tenant_export as service

CHUNK = 1 << 20


def slices(data: bytes) -> Iterator[bytes]:
    """Fixed 1 MiB slices: iterating BytesIO yields one chunk per newline byte."""
    return (data[i : i + CHUNK] for i in range(0, len(data), CHUNK))


router = APIRouter(prefix="/api/v1/organization/export", tags=["organization"])
# One shared window for the request and the download: both are expensive and sensitive (SEC-010).
THROTTLED = [Depends(per_identity(TENANT_EXPORTS))]


def with_second_step(
    request: Request,
    context: Annotated[
        AuthorizationContext, Depends(require("organization.admin", organization_target))
    ],
) -> AuthorizationContext:
    """A custom role may carry organization.admin without the mandatory factor of the built-in one;
    everything the organization holds still needs it (E18-S14 P2)."""
    if not mfa_enrolled(request.state.session.identity_id):
        raise ProblemError(
            ErrorCode.MFA_ENROLLMENT_REQUIRED, headers={"WWW-Authenticate": "mfa-enroll"}
        )
    return context


Administrator = Annotated[AuthorizationContext, Depends(with_second_step)]


def who_may_reveal(
    context: Administrator,  # first: the second step is asked for before the permission
    _: Annotated[
        AuthorizationContext, Depends(require("vendor.sensitive.reveal", organization_target))
    ],
) -> AuthorizationContext:
    """The export holds every vendor's bank and tax details in full, which the vendor page shows
    only to a holder of this permission (VEN-014, E30-S18)."""
    return context


Exporter = Annotated[AuthorizationContext, Depends(who_may_reveal)]


@router.post("", status_code=202, response_model=service.TenantExportRead, dependencies=THROTTLED)
def request_export(context: Exporter, connection: Connection) -> service.TenantExportRead:
    return service.request_export(connection, current_scope(), context.user_id)


@router.get("", response_model=list[service.TenantExportRead])
def list_exports(context: Administrator, connection: Connection) -> list[service.TenantExportRead]:
    return service.list_exports(connection, current_scope())


@router.get(
    "/{id}/parts/{n}",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
    dependencies=THROTTLED,
)
def download_part(
    id: UUID, n: int, context: Exporter, connection: Connection, storage: StoragePort
) -> Response:
    # Streamed, no Content-Length: Cloud Run may cap a buffered HTTP/1 response near 32 MiB.
    data, name = service.open_part(connection, current_scope(), context.user_id, id, n, storage)
    return StreamingResponse(
        slices(data),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )
