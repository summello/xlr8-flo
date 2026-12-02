"""Scoped queries for warehouses."""

from collections.abc import Mapping

import psycopg

from flo.kernel.db.repo import ScopedRepo
from flo.kernel.tenancy.context import Scope

WAREHOUSE = (
    "SELECT w.id, w.unit_id, u.code, w.code, w.name, w.active, w.row_version, "
    "w.created_at, w.updated_at FROM warehouse w "
    "JOIN org_unit u ON u.org_id = w.org_id AND u.id = w.unit_id "
)


class WarehouseRepository(ScopedRepo[object]):
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def execute(
        self, query: str, params: Mapping[str, object] | None = None
    ) -> psycopg.Cursor[tuple[object, ...]]:
        return self.connection.execute(query, self.scoped_params(params))
