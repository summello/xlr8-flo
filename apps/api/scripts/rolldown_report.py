#!/usr/bin/env python3
"""E14-S08: who newly gains access when a unit grant starts covering every unit beneath it (D-24).

Read-only. Computed from `org_unit` and `user_role`, so it gives the same answer before or after
migration 20261203_0104. Run: `cd apps/api && uv run python scripts/rolldown_report.py`.
"""

from __future__ import annotations

import csv
import sys
from typing import cast
from uuid import UUID

import psycopg

from flo.api.document_types import register_document_types
from flo.kernel.config import Settings
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import approve_permission, registered_document_types
from flo.modules.imports.reports import safe_cell

HEADER = (
    "organization",
    "user_email",
    "user_id",
    "role",
    "granted_unit",
    "covered_unit",
    "covered_unit_kind",
    "permissions",
    "approval_permissions",
)

# A grant the user already holds on the covered unit (directly or org-wide) adds nothing.
QUERY = """
WITH RECURSIVE below (top_id, unit_id) AS (
    SELECT parent_id, id FROM org_unit WHERE org_id = %(org_id)s AND parent_id IS NOT NULL
    UNION
    SELECT u.parent_id, b.unit_id FROM below b
      JOIN org_unit u ON u.org_id = %(org_id)s AND u.id = b.top_id
     WHERE u.parent_id IS NOT NULL
)
SELECT i.email, i.id, r.code, g.code, c.code, c.kind,
       ARRAY(SELECT p.permission_code FROM role_permission p
              WHERE p.org_id = %(org_id)s AND p.role_id = r.id ORDER BY 1)
  FROM user_role a
  JOIN below b ON b.top_id = a.scope_id
  JOIN org_unit g ON g.org_id = %(org_id)s AND g.id = b.top_id
  JOIN org_unit c ON c.org_id = %(org_id)s AND c.id = b.unit_id
  JOIN role r ON r.org_id = %(org_id)s AND r.id = a.role_id
  JOIN identity i ON i.id = a.user_id AND i.status <> 'deactivated'
 WHERE a.org_id = %(org_id)s AND a.scope_type = 'bu'
   AND (a.effective_from IS NULL OR a.effective_from <= CURRENT_TIMESTAMP)
   AND NOT EXISTS (
       SELECT 1 FROM user_role d
        WHERE d.org_id = %(org_id)s AND d.user_id = a.user_id AND d.role_id = a.role_id
          AND (d.effective_from IS NULL OR d.effective_from <= CURRENT_TIMESTAMP)
          AND (d.scope_type = 'org' OR (d.scope_type = 'bu' AND d.scope_id = c.id)))
 ORDER BY i.email, r.code, g.code, c.code
"""


def report(connection: psycopg.Connection[tuple[object, ...]]) -> list[tuple[str, ...]]:
    register_document_types()
    approving = {approve_permission(kind) for kind in registered_document_types()}
    organizations = connection.execute(
        "SELECT org_id, code FROM organization_code ORDER BY code"
    ).fetchall()
    rows: list[tuple[str, ...]] = []
    for org_id, org_code in organizations:
        scope = Scope(cast(UUID, org_id))
        with tenant_transaction(cast(RlsSession, connection), scope):
            for found in connection.execute(QUERY, {"org_id": scope.org_id}).fetchall():
                permissions = cast("list[str]", found[6])
                cells = (
                    org_code,
                    *found[:6],
                    " ".join(permissions),
                    " ".join(p for p in permissions if p in approving),
                )
                # Spreadsheet formula injection: the operator opens this file.
                rows.append(tuple(str(safe_cell(cell)) for cell in cells))
    return rows


def main() -> int:
    configured = Settings().database_url
    if configured is None:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2
    url = configured.get_secret_value().replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url, autocommit=True) as connection:
        connection.read_only = True  # Postgres itself refuses any write.
        rows = report(connection)
    writer = csv.writer(sys.stdout)
    writer.writerow(HEADER)
    writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
