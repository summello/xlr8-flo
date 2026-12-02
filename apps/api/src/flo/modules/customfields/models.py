"""Only tenant-scoped custom field definition queries."""

from collections.abc import Mapping
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from flo.kernel.db.repo import ScopedRepo
from flo.kernel.tenancy.context import Scope

FIELDS = (
    "id",
    "document_type",
    "key",
    "field_type",
    "label",
    "help_text",
    "required",
    "default_value",
    "validation",
    "unit_id",
    "effective_from",
    "effective_to",
    "display_order",
    "read_permission",
    "edit_permission",
    "searchable",
    "reportable",
    "created_at",
    "created_by",
    "retired_at",
    "retired_by",
    "version",
)
COLUMNS = ", ".join(FIELDS)
# Columns a PATCH may change, in the order of the UPDATE below.
EDITABLE = FIELDS[4:17]


class DefinitionRepository(ScopedRepo[object]):
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def rows(
        self, where: str, params: Mapping[str, object] | None = None
    ) -> list[dict[str, object]]:
        cursor = self.connection.execute(
            f"SELECT {COLUMNS} FROM custom_field_definition WHERE org_id = %(org_id)s {where}",  # noqa: S608
            self.scoped_params(params),
        )
        return [dict(zip(FIELDS, row, strict=True)) for row in cursor.fetchall()]

    def get(self, id: UUID, *, lock: bool = False) -> dict[str, object] | None:
        found = self.rows("AND id = %(id)s" + (" FOR UPDATE" if lock else ""), {"id": id})
        return found[0] if found else None

    def insert(self, row: Mapping[str, object]) -> None:
        names = [name for name in FIELDS if name in row]
        self.connection.execute(
            f"INSERT INTO custom_field_definition (org_id, {', '.join(names)}) "  # noqa: S608
            f"VALUES (%(org_id)s, {', '.join(f'%({name})s' for name in names)})",
            self.scoped_params(_wire(row)),
        )

    def update(self, id: UUID, row: Mapping[str, object]) -> None:
        sets = ", ".join(f"{name} = %({name})s" for name in (*EDITABLE, "retired_at", "retired_by"))
        self.connection.execute(
            f"UPDATE custom_field_definition SET {sets}, version = version + 1 "  # noqa: S608
            "WHERE org_id = %(org_id)s AND id = %(id)s",
            self.scoped_params(_wire(row) | {"id": id}),
        )


def _wire(row: Mapping[str, object]) -> dict[str, object]:
    return {
        name: Jsonb(value)
        if name in ("default_value", "validation") and value is not None
        else value
        for name, value in row.items()
    }
