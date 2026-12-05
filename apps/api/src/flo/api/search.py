"""Global search across the records the caller may already list (XFN-001)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from flo.api.org import Connection
from flo.kernel.authz import GrantedScopes, require_granted
from flo.kernel.tenancy.context import current_scope
from flo.modules.search.schemas import SearchGrants, SearchResult
from flo.modules.search.service import SearchService

router = APIRouter(prefix="/api/v1/search", tags=["search"])


@router.get("", response_model=SearchResult)
def search(
    projects: Annotated[GrantedScopes, Depends(require_granted("project.read"))],
    requisitions: Annotated[GrantedScopes, Depends(require_granted("requisition.view"))],
    rfqs: Annotated[GrantedScopes, Depends(require_granted("rfq.view"))],
    orders: Annotated[GrantedScopes, Depends(require_granted("purchase_order.view"))],
    vendors: Annotated[GrantedScopes, Depends(require_granted("vendor.view"))],
    connection: Connection,
    q: Annotated[str, Query(min_length=2, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=10)] = 5,
) -> SearchResult:
    return SearchService(connection, current_scope(), projects.user_id).search(
        q, limit, SearchGrants(projects, requisitions, rfqs, orders, vendors)
    )
