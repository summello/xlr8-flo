"""Fan-out over the five authorized list services; this module owns no query of its own.

Each list narrows rows to the caller's grant before it counts, orders or limits, so a hit
appears only where that list route would show it (E15-S03 R4).
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from collections.abc import Sequence
from uuid import UUID

import psycopg

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing.service import PurchaseOrderService
from flo.modules.requisitions.service import RequisitionService
from flo.modules.search.schemas import (
    SearchGrants,
    SearchGroup,
    SearchHit,
    SearchResult,
    SearchType,
    invalid,
)
from flo.modules.sourcing.service import RfqService
from flo.modules.vendors.service import VendorService

__all__ = ["SearchService"]

logger = logging.getLogger(__name__)

SEARCH_LIMIT = 60
SEARCH_WINDOW_SECONDS = 60
_clock = time.monotonic
_lock = threading.Lock()
# ponytail: per-instance memory, so N Cloud Run instances allow N x 60/min; the aggregate edge
# limit is E19-S03's. Expired entries are dropped when the dict passes 10_000 keys.
_windows: dict[tuple[UUID, UUID], tuple[float, int]] = {}


def _throttle(org_id: UUID, identity_id: UUID) -> None:
    """Fixed window per identity in one organization (SEC-010)."""
    with _lock:
        now = _clock()
        if len(_windows) > 10_000:
            for key, (start, _) in list(_windows.items()):
                if now - start >= SEARCH_WINDOW_SECONDS:
                    del _windows[key]
        start, count = _windows.get((org_id, identity_id), (now, 0))
        if now - start >= SEARCH_WINDOW_SECONDS:
            start, count = now, 0
        count += 1
        _windows[(org_id, identity_id)] = (start, count)
    if count <= SEARCH_LIMIT:
        return
    # The query text is never logged: it can carry a person's or a vendor's name.
    digest = hashlib.sha256(f"{org_id}:{identity_id}".encode()).hexdigest()[:8]
    logger.warning("search.throttled key=%s count=%s", digest, count)
    wait = max(1, math.ceil(start + SEARCH_WINDOW_SECONDS - now))
    raise ProblemError(
        ErrorCode.TOO_MANY_REQUESTS,
        detail="Too many searches. Wait a moment and try again.",
        headers={"Retry-After": str(wait)},
        checks={"problem": "search_throttled"},
    )


def _group(
    type_: SearchType, rows: Sequence[tuple[UUID, str, str, str]], more: bool
) -> SearchGroup:
    hits = [SearchHit(id=i, number=n, label=label, status=s) for i, n, label, s in rows]
    return SearchGroup(type=type_, hits=hits, more=more)


class SearchService:
    def __init__(
        self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope, actor_id: UUID
    ) -> None:
        self.connection, self.scope, self.actor_id = connection, scope, actor_id

    def search(self, q: str, limit: int, grants: SearchGrants) -> SearchResult:
        _throttle(self.scope.org_id, self.actor_id)
        needle = q.strip()
        if len(needle) < 2:
            raise invalid("q", "Type at least two characters.")
        args = (self.connection, self.scope, self.actor_id)
        # Always the grant object: None would mean the whole organization.
        projects = ProjectService(*args).list(
            granted=grants.projects,
            q=needle,
            sort="created_at",
            direction="desc",
            page_size=limit,
        )
        held = grants.requisitions
        requisitions = RequisitionService(*args).list(
            visible=None if held.org_wide else (list(held.bu_ids), list(held.project_ids)),
            q=needle,
            sort="updated_at",
            direction="desc",
            page_size=limit,
        )
        rfqs = RfqService(*args).list_rfqs(
            visible=None if grants.rfqs.org_wide else list(grants.rfqs.bu_ids),
            tab="all",
            q=needle,
            page_size=limit,
        )
        orders = PurchaseOrderService(*args).list_orders(
            grants.orders, "all", None, page_size=limit, q=needle
        )
        # Vendors need an organization-level grant, as their own list and record routes do.
        vendors = (
            VendorService(*args).search(q=needle, limit=limit) if grants.vendors.org_wide else None
        )
        return SearchResult(
            q=needle,
            groups=[
                _group(
                    "project",
                    [(r.id, r.number, r.name, r.status) for r in projects.rows],
                    projects.next_cursor is not None,
                ),
                _group(
                    "requisition",
                    [(r.id, r.number, r.title, r.status) for r in requisitions.rows],
                    requisitions.next_cursor is not None,
                ),
                _group(
                    "rfq",
                    [(r.id, r.number, r.title, r.status) for r in rfqs.rows],
                    rfqs.next_cursor is not None,
                ),
                _group(
                    "purchase_order",
                    [(r.id, r.number, r.vendor_name, r.status) for r in orders.rows],
                    orders.next_cursor is not None,
                ),
                _group(
                    "vendor",
                    [(r.id, r.number, r.trading_name, r.status) for r in vendors.rows]
                    if vendors
                    else [],
                    vendors is not None and vendors.next_cursor is not None,
                ),
            ],
        )
