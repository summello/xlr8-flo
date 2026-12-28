"""Organization to unit to project to document drill-down, over the visible tree (E15-S04).

Every figure is a live sum of `project_balance` or `ledger_entry`. A node's totals are the sum
of the rows listed beneath it (a project adds its own balance), per currency.
"""

import base64
import json
from collections.abc import Callable, Iterable
from datetime import datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

from flo.kernel.authz import GrantedScopes, granted_params, granted_rows
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import SummaryCurrency, live
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService
from flo.modules.reporting.schemas import (
    DrillDocument,
    DrillDocumentPage,
    DrillOrganization,
    DrillProject,
    DrillProjectNode,
    DrillUnit,
    DrillUnitNode,
)
from flo.modules.reporting.summaries import Conn, _SummaryRepository

_AMOUNTS = ("allocated", "reserved", "committed", "actual", "available")


def _money(values: Iterable[object]) -> list[str]:
    return [format(cast(Decimal, value), ".4f") for value in values]


def _total(groups: Iterable[list[SummaryCurrency]]) -> list[SummaryCurrency]:
    sums: dict[str, list[Decimal]] = {}
    for row in (row for group in groups for row in group):
        held = sums.setdefault(row.currency, [Decimal(0)] * len(_AMOUNTS))
        for i, name in enumerate(_AMOUNTS):
            held[i] += Decimal(getattr(row, name))
    return [
        SummaryCurrency(currency=currency, **dict(zip(_AMOUNTS, _money(held), strict=True)))
        for currency, held in sorted(sums.items())
    ]


def _page[T](
    items: list[T],
    sort_key: Callable[[T], tuple[str, ...]],
    width: int,
    node: str,
    cursor: str | None,
    page_size: int,
) -> tuple[list[T], str | None]:
    """Keyset page in Python; `sort_key` is the sort values followed by the row id."""
    # ponytail: every child group of one node is aggregated per page; move the keyset into SQL
    # with a separate totals statement under REPEATABLE READ if a node passes ~5k children.
    after: tuple[str, ...] | None = None
    if cursor is not None:
        try:
            decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
            after = (*decoded["key"], decoded["id"])
            if (
                decoded["node"] != node
                or len(after) != width
                or not all(isinstance(part, str) for part in after)
            ):
                raise ValueError("cursor mismatch")
        except (ValueError, KeyError, TypeError) as exc:
            message = "Invalid cursor. Restart paging."
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=message,
                errors=(ProblemFieldError(field="cursor", message=message),),
            ) from exc
    rows = sorted(items, key=sort_key)
    if after is not None:
        rows = [row for row in rows if sort_key(row) > after]
    page = rows[:page_size]
    if len(rows) <= page_size:
        return page, None
    *key, last_id = sort_key(page[-1])
    encoded = json.dumps({"node": node, "key": key, "id": last_id}).encode()
    return page, base64.urlsafe_b64encode(encoded).decode()


def _tree(
    conn: Conn,
    scope: Scope,
    granted: GrantedScopes,
    *,
    seed: str,
    key: str,
    nodes: str,
    unit_id: UUID | None = None,
    project_id: UUID | None = None,
) -> tuple[datetime, dict[str, list[tuple[dict[str, object], list[SummaryCurrency]]]]]:
    """One statement: the level's nodes, each with the sum of its visible sub-tree (D2).

    `seed`, `key` and `nodes` are code constants. A project is counted only when it is not
    abandoned, and it and every project between it and its seed pass the row filter.
    `project_id` adds that project's own balance under its own id.
    """
    rows = (
        _SummaryRepository(conn, scope)
        .execute(
            f"WITH RECURSIVE tree AS (SELECT p.id, p.currency, {key} AS key FROM project p "
            "WHERE p.org_id = %(org_id)s AND p.status <> 'deleted' "
            f"AND {live('p')} AND {granted_rows('p.id')} AND {seed} "
            "UNION ALL SELECT c.id, c.currency, t.key FROM tree t "
            "JOIN project c ON c.parent_id = t.id AND c.org_id = %(org_id)s "
            f"WHERE c.status <> 'deleted' AND {live('c')} AND {granted_rows('c.id')}), "
            "counted AS (SELECT id, currency, key FROM tree UNION ALL "
            "SELECT id, currency, id FROM project "
            "WHERE org_id = %(org_id)s AND id = %(project)s), "
            "sums AS (SELECT t.key, t.currency, "
            + ", ".join(f"COALESCE(SUM(b.{name}), 0) AS {name}" for name in _AMOUNTS)
            + " FROM counted t LEFT JOIN project_balance b "
            "ON b.project_id = t.id AND b.org_id = %(org_id)s GROUP BY t.key, t.currency), "
            f"nodes AS ({nodes}) "
            "SELECT now(), n.level, n.id, n.info, s.currency, "
            + ", ".join(f"s.{name}" for name in _AMOUNTS)
            + " FROM (SELECT 1) one LEFT JOIN nodes n ON true "
            "LEFT JOIN sums s ON s.key = n.id ORDER BY s.currency",
            {
                "unit": unit_id,
                "project": project_id,
                "units": sorted(granted.bu_ids),
                **granted_params(granted),
            },
        )
        .fetchall()
    )
    found: dict[tuple[str, object], tuple[dict[str, object], list[SummaryCurrency]]] = {}
    for _, level, node_id, info, currency, *amounts in rows:
        if level is None:
            continue
        held = found.setdefault((cast(str, level), node_id), (cast(dict[str, object], info), []))
        if currency is not None:
            held[1].append(
                SummaryCurrency(
                    currency=cast(str, currency),
                    **dict(zip(_AMOUNTS, _money(amounts), strict=True)),
                )
            )
    levels: dict[str, list[tuple[dict[str, object], list[SummaryCurrency]]]] = {}
    for (level, _), value in found.items():
        levels.setdefault(level, []).append(value)
    return cast(datetime, rows[0][0]), levels


# A unit is listed only if the caller could open its node (D3).
_OPENABLE_UNITS = (
    "SELECT 'unit' AS level, u.id, to_jsonb(u) AS info FROM org_unit u "
    "WHERE u.org_id = %(org_id)s AND (%(granted_all)s OR u.id = ANY(%(units)s::uuid[]))"
)
_GROUPED_PROJECTS = (
    "SELECT 'project' AS level, p.id, to_jsonb(p) AS info FROM project p "
    "WHERE p.org_id = %(org_id)s AND p.id IN (SELECT key FROM sums)"
)


def _units(
    found: list[tuple[dict[str, object], list[SummaryCurrency]]],
) -> list[DrillUnit]:
    units = [DrillUnit.model_validate({**info, "totals": totals}) for info, totals in found]
    return sorted(units, key=_unit_key)


def _unit_key(row: DrillUnit) -> tuple[str, str]:
    return row.code, str(row.id)


def _project_key(row: DrillProject) -> tuple[str, str]:
    return row.number, str(row.id)


def _projects(
    found: list[tuple[dict[str, object], list[SummaryCurrency]]],
) -> list[DrillProject]:
    return [DrillProject.model_validate({**info, "totals": totals}) for info, totals in found]


def organization(
    conn: Conn, scope: Scope, cursor: str | None, page_size: int, *, granted: GrantedScopes
) -> DrillOrganization:
    with tenant_transaction(cast(RlsSession, conn), scope):
        at, levels = _tree(
            conn,
            scope,
            granted,
            seed="p.parent_id IS NULL",
            key="p.bu_id",
            nodes=_OPENABLE_UNITS,
        )
        units = _units(levels.get("unit", []))
        rows, next_cursor = _page(units, _unit_key, 2, "org", cursor, page_size)
        return DrillOrganization(
            totals=_total(u.totals for u in units),
            rows=rows,
            next_cursor=next_cursor,
            refresh="live",
            refreshed_at=at,
        )


def unit(
    conn: Conn,
    scope: Scope,
    unit_id: UUID,
    cursor: str | None,
    page_size: int,
    *,
    granted: GrantedScopes,
) -> DrillUnitNode:
    with tenant_transaction(cast(RlsSession, conn), scope):
        node = OrgService(conn, scope).get_unit(unit_id)
        children = "SELECT id FROM org_unit WHERE org_id = %(org_id)s AND parent_id = %(unit)s"
        at, levels = _tree(
            conn,
            scope,
            granted,
            seed=f"p.parent_id IS NULL AND (p.bu_id = %(unit)s OR p.bu_id IN ({children}))",
            # Own projects group by project; a child unit's projects group by that unit.
            key="CASE WHEN p.bu_id = %(unit)s THEN p.id ELSE p.bu_id END",
            nodes=f"{_OPENABLE_UNITS} AND u.parent_id = %(unit)s UNION ALL {_GROUPED_PROJECTS}",
            unit_id=unit_id,
        )
        projects = _projects(levels.get("project", []))
        rows, next_cursor = _page(projects, _project_key, 2, str(unit_id), cursor, page_size)
        return DrillUnitNode(
            unit=DrillUnit.model_validate(
                {**node.model_dump(), "totals": _total(p.totals for p in projects)}
            ),
            # ponytail: child units are listed whole; page them if a unit passes 200 direct children
            units=_units(levels.get("unit", [])),
            rows=rows,
            next_cursor=next_cursor,
            refresh="live",
            refreshed_at=at,
        )


def _visible_project(conn: Conn, scope: Scope, project_id: UUID, granted: GrantedScopes) -> None:
    ProjectService(conn, scope).get(project_id)
    if not (granted.org_wide or project_id in granted.project_ids):
        raise ProblemError(ErrorCode.NOT_FOUND)


def project(
    conn: Conn,
    scope: Scope,
    project_id: UUID,
    cursor: str | None,
    page_size: int,
    *,
    granted: GrantedScopes,
) -> DrillProjectNode:
    with tenant_transaction(cast(RlsSession, conn), scope):
        _visible_project(conn, scope, project_id, granted)
        at, levels = _tree(
            conn,
            scope,
            granted,
            seed="p.parent_id = %(project)s",
            key="p.id",
            nodes="SELECT CASE WHEN p.id = %(project)s THEN 'own' ELSE 'project' END AS level, "
            "p.id, to_jsonb(p) AS info FROM project p "
            "WHERE p.org_id = %(org_id)s AND p.id IN (SELECT key FROM sums)",
            project_id=project_id,
        )
        [(info, own)] = levels["own"]
        children = _projects(levels.get("project", []))
        rows, next_cursor = _page(children, _project_key, 2, str(project_id), cursor, page_size)
        return DrillProjectNode(
            project=DrillProject.model_validate(
                {**info, "totals": _total([own, *(c.totals for c in children)])}
            ),
            own=own,
            rows=rows,
            next_cursor=next_cursor,
            refresh="live",
            refreshed_at=at,
        )


# D4: a document is identified only to a caller who could read it at its own route.
_REQUISITION_VISIBLE = (
    "(%(req_all)s OR (r.standalone AND r.bu_id = ANY(%(req_units)s::uuid[])) "
    "OR (NOT r.standalone AND r.project_id = ANY(%(req_projects)s::uuid[])))"
)
_ORDER_VISIBLE = "(%(po_all)s OR po.unit_id = ANY(%(po_units)s::uuid[]))"
_DOCUMENTS = (
    "SELECT now(), d.* FROM (SELECT 1) one LEFT JOIN ("
    "SELECT e.source_type, "
    f"COALESCE(CASE WHEN {_REQUISITION_VISIBLE} THEN r.id END, "
    f"CASE WHEN {_ORDER_VISIBLE} THEN po.id END) AS document_id, "
    f"COALESCE(CASE WHEN {_REQUISITION_VISIBLE} THEN r.number END, "
    f"CASE WHEN {_ORDER_VISIBLE} THEN po.number END) AS number, e.currency, "
    + ", ".join(
        f"COALESCE(SUM(e.amount) FILTER (WHERE e.bucket = '{name}'), 0) AS {name}"
        for name in _AMOUNTS[:-1]
    )
    + " FROM ledger_entry e "
    "LEFT JOIN requisition r ON e.source_type = 'requisition' "
    "AND r.org_id = e.org_id AND r.id = e.source_id "
    "LEFT JOIN purchase_order po ON e.source_type = 'purchase_order' "
    "AND po.org_id = e.org_id AND po.id = e.source_id "
    "WHERE e.org_id = %(org_id)s AND e.project_id = %(project)s "
    "GROUP BY 1, 2, 3, 4) d ON true"
)


def _document_key(row: DrillDocument) -> tuple[str, ...]:
    document = str(row.document_id) if row.document_id else ""
    return row.source_type, row.number or "", document, row.currency, document


def documents(
    conn: Conn,
    scope: Scope,
    project_id: UUID,
    cursor: str | None,
    page_size: int,
    *,
    granted: GrantedScopes,
    requisitions: GrantedScopes,
    purchase_orders: GrantedScopes,
) -> DrillDocumentPage:
    with tenant_transaction(cast(RlsSession, conn), scope):
        _visible_project(conn, scope, project_id, granted)
        found = (
            _SummaryRepository(conn, scope)
            .execute(
                _DOCUMENTS,
                {
                    "project": project_id,
                    "req_all": requisitions.org_wide,
                    "req_units": sorted(requisitions.bu_ids),
                    "req_projects": sorted(requisitions.project_ids),
                    "po_all": purchase_orders.org_wide,
                    "po_units": sorted(purchase_orders.bu_ids),
                },
            )
            .fetchall()
        )
        items = [
            DrillDocument.model_validate(
                {
                    "source_type": source,
                    "document_id": document_id,
                    "number": number,
                    "currency": currency,
                    **dict(zip(_AMOUNTS[:-1], _money(amounts), strict=True)),
                }
            )
            for _, source, document_id, number, currency, *amounts in found
            if source is not None
        ]
        rows, next_cursor = _page(items, _document_key, 5, str(project_id), cursor, page_size)
        return DrillDocumentPage(
            project_id=project_id,
            rows=rows,
            next_cursor=next_cursor,
            refresh="live",
            refreshed_at=cast(datetime, found[0][0]),
        )
