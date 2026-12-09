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

ASSET = (
    "SELECT a.id, a.unit_id, u.code, a.asset_number, a.description, a.category_code, "
    "a.status_code, a.project_id, a.po_id, a.po_line_no, a.purchase_cost, a.currency, "
    "a.acquisition_date, a.location_id, a.custodian_id, a.serial_number, a.row_version, "
    "a.created_at, a.updated_at FROM fixed_asset a "
    "JOIN org_unit u ON u.org_id = a.org_id AND u.id = a.unit_id "
)


class WarehouseRepository(ScopedRepo[object]):
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def execute(
        self, query: str, params: Mapping[str, object] | None = None
    ) -> psycopg.Cursor[tuple[object, ...]]:
        return self.connection.execute(query, self.scoped_params(params))
