"""Scoped query path for organization data."""

from collections.abc import Mapping

import psycopg

from flo.kernel.db.repo import ScopedRepo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope


class OrgRepository(ScopedRepo[object]):
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def execute(
        self, query: str, params: Mapping[str, object] | None = None
    ) -> psycopg.Cursor[tuple[object, ...]]:
        return self.connection.execute(query, self.scoped_params(params))

    def lock_organization(self, *, posting: bool = False) -> None:
        """Serialize structure and override mutations, including absent setting rows.

        `posting` still excludes every other holder, but not the foreign-key share lock that a
        concurrent money posting already has: a plain FOR UPDATE would deadlock two of them.
        """
        self.execute(
            "SELECT id FROM organization WHERE org_id = %(org_id)s"
            + (" FOR NO KEY UPDATE" if posting else " FOR UPDATE")
        )

    def base_currency(self, *, lock: bool = True) -> str | None:
        row = self.execute(
            "SELECT base_currency FROM organization WHERE org_id = %(org_id)s"
            + (" FOR UPDATE" if lock else "")
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return str(row[0]) if row[0] is not None else None

    def set_base_currency(self, currency: str) -> None:
        self.execute(
            "UPDATE organization SET base_currency = %(currency)s WHERE org_id = %(org_id)s",
            {"currency": currency},
        )

    def unit(self, unit_id: object) -> dict[str, object] | None:
        row = self.execute(
            """SELECT id, parent_id, code, name, kind, active, created_at
            FROM org_unit WHERE org_id = %(org_id)s AND id = %(id)s""",
            {"id": unit_id},
        ).fetchone()
        if row is None:
            return None
        return dict(
            zip(
                ("id", "parent_id", "code", "name", "kind", "active", "created_at"),
                row,
                strict=True,
            )
        )

    def address(self, unit_id: object, address_id: object) -> dict[str, object] | None:
        row = self.execute(
            """SELECT id, unit_id, kind, line1, line2, city, region, postal_code,
            country, effective_from, effective_to, created_by, created_at
            FROM org_address WHERE org_id = %(org_id)s
            AND unit_id = %(unit_id)s AND id = %(id)s""",
            {"unit_id": unit_id, "id": address_id},
        ).fetchone()
        if row is None:
            return None
        return dict(
            zip(
                (
                    "id",
                    "unit_id",
                    "kind",
                    "line1",
                    "line2",
                    "city",
                    "region",
                    "postal_code",
                    "country",
                    "effective_from",
                    "effective_to",
                    "created_by",
                    "created_at",
                ),
                row,
                strict=True,
            )
        )

    def master(
        self, kind: str, record_id: object, *, lock: bool = False
    ) -> dict[str, object] | None:
        row = self.execute(
            """SELECT id, kind, code, name, attributes, effective_from, effective_to,
            active, created_at, updated_at FROM master_record
            WHERE org_id = %(org_id)s AND kind = %(kind)s AND id = %(id)s"""
            + (" FOR UPDATE" if lock else ""),
            {"kind": kind, "id": record_id},
        ).fetchone()
        if row is None:
            return None
        return dict(
            zip(
                (
                    "id",
                    "kind",
                    "code",
                    "name",
                    "attributes",
                    "effective_from",
                    "effective_to",
                    "active",
                    "created_at",
                    "updated_at",
                ),
                row,
                strict=True,
            )
        )
