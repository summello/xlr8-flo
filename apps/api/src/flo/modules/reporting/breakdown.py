"""Balances grouped by one reporting dimension (E16-S10: D-64, D-65, D-66)."""

from datetime import datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

from flo.kernel.authz import GrantedScopes, granted_params, granted_rows
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import SummaryCurrency, live
from flo.modules.customfields import service as customfields
from flo.modules.customfields.schemas import TagSwatch
from flo.modules.reporting.schemas import BreakdownRead, BreakdownRow, KpiScope
from flo.modules.reporting.summaries import Conn, _SummaryRepository

_AMOUNTS = ("allocated", "reserved", "committed", "actual", "available")
# A tree follows its root's tags; a root holding two tags is counted under both.
_BREAKDOWN = (
    "SELECT now(), r.* FROM (SELECT 1) one LEFT JOIN ("
    "SELECT t.id, t.name, t.retired_at IS NOT NULL, t.swatch, "
    "p.currency, array_agg(DISTINCT root.id), "
    + ", ".join(f"COALESCE(SUM(b.{name}), 0)" for name in _AMOUNTS)
    + " FROM project p "
    "JOIN project root ON root.org_id = p.org_id AND root.id = p.root_id "
    "LEFT JOIN project_balance b ON b.org_id = p.org_id AND b.project_id = p.id "
    "LEFT JOIN document_tag d ON d.org_id = p.org_id AND d.document_type = 'project' "
    "AND d.document_id = root.id AND d.group_id = %(group)s "
    "LEFT JOIN label_tag t ON t.org_id = p.org_id AND t.id = d.tag_id "
    "WHERE p.org_id = %(org_id)s AND p.status <> 'deleted' AND root.status <> 'deleted' "
    f"AND {live('root')} AND {granted_rows('p.id')} "
    "AND (%(unit)s::uuid IS NULL OR root.bu_id = %(unit)s) "
    "GROUP BY t.id, p.currency) r ON true "
    "ORDER BY (r.id IS NULL), lower(r.name), r.id, r.currency"
)


def breakdown(
    conn: Conn,
    scope: Scope,
    group_id: UUID,
    target: KpiScope,
    *,
    granted: GrantedScopes,
    caller: GrantedScopes,
) -> BreakdownRead:
    """`caller` is the unfiltered grant that shows the dimension; `granted` selects the rows.
    No total exists: rows of a multi-select group overlap (D-64)."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        dimensions = customfields.reportable_groups(conn, scope, caller)
        group = next((g for g in dimensions if g.id == group_id), None)
        if group is None:
            raise customfields.not_reportable()
        found = (
            _SummaryRepository(conn, scope)
            .execute(
                _BREAKDOWN,
                {"group": group_id, "unit": target.id, **granted_params(granted)},
            )
            .fetchall()
        )
    rows: dict[object, BreakdownRow] = {}
    roots: dict[object, set[UUID]] = {}
    for _, tag_id, name, retired, swatch, currency, trees, *amounts in found:
        if currency is None:
            continue
        row = rows.setdefault(
            tag_id,
            BreakdownRow(
                tag_id=cast("UUID | None", tag_id),
                name=cast(str, name) if tag_id else "(No value)",
                retired=bool(retired) and tag_id is not None,
                swatch=cast(TagSwatch | None, swatch),
                trees=0,
                totals=[],
            ),
        )
        roots.setdefault(tag_id, set()).update(cast(list[UUID], trees))
        row.trees = len(roots[tag_id])
        row.totals.append(
            SummaryCurrency(
                currency=cast(str, currency),
                **{
                    key: format(cast(Decimal, value), ".4f")
                    for key, value in zip(_AMOUNTS, amounts, strict=True)
                },
            )
        )
    return BreakdownRead(
        group=group,
        scope=target,
        overlapping=group.selection == "multi",
        rows=list(rows.values()),
        refreshed_at=cast(datetime, found[0][0]),
        refresh="live",
    )
