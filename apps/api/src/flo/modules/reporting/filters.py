"""Tag filters narrow the caller's row grant, so no report learns about tags (E16-S10)."""

from collections.abc import Sequence
from typing import cast
from uuid import UUID

from flo.kernel.authz import GrantedScopes
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields import service as customfields
from flo.modules.reporting.summaries import Conn, _SummaryRepository


def narrow(
    conn: Conn, scope: Scope, granted: GrantedScopes, roots: frozenset[UUID]
) -> GrantedScopes:
    """The visible members of the matching trees. Never widens; unit openability is unchanged."""
    # ponytail: the narrowed list travels as one array, granted_params' ceiling (~5k projects).
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = _SummaryRepository(conn, scope)
        members = frozenset(
            cast(UUID, row[0])
            for row in repo.execute(
                "SELECT id FROM project WHERE org_id = %(org_id)s "
                "AND root_id = ANY(%(roots)s::uuid[]) AND status <> 'deleted'",
                {"roots": list(roots)},
            ).fetchall()
        )
        units = granted.bu_ids
        if granted.org_wide:
            units = frozenset(
                cast(UUID, row[0])
                for row in repo.execute(
                    "SELECT id FROM org_unit WHERE org_id = %(org_id)s", {}
                ).fetchall()
            )
        else:
            members &= granted.project_ids
    return GrantedScopes(granted.user_id, False, units, members)


def filter_labels(
    conn: Conn,
    scope: Scope,
    granted: GrantedScopes,
    tags: Sequence[UUID],
    no_value: Sequence[UUID],
) -> list[str]:
    """`Group: Tag, Tag` and `Group: (No value)` for an export's context (RPT-010, TAG-012)."""
    if not tags and not no_value:
        return []
    labels = []
    for group in customfields.reportable_groups(conn, scope, granted):
        if names := [tag.name for tag in group.tags if tag.id in tags]:
            labels.append(f"{group.name}: {', '.join(names)}")
        if group.id in no_value:
            labels.append(f"{group.name}: (No value)")
    return labels
