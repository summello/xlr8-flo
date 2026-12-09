"""Only tenant-scoped custom field and label queries."""

from collections.abc import Mapping, Sequence
from typing import cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import JsonValue

from flo.kernel.db.repo import ScopedRepo
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import ActiveRule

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
    "sensitive",
    "propagate_from",
    "created_at",
    "created_by",
    "retired_at",
    "retired_by",
    "version",
    "values_count",
)
COLUMNS = ", ".join(FIELDS)
# Columns a PATCH may change, in the order of the UPDATE below.
EDITABLE = FIELDS[4 : FIELDS.index("created_at")]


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

    def lock_for_values(
        self, document_type: str, keys: Sequence[str], creating: bool
    ) -> list[dict[str, object]]:
        """Lock the touched definitions (all of the type on create), in id order."""
        return self.rows(
            "AND document_type = %(document_type)s AND (key = ANY(%(keys)s) OR %(creating)s) "
            "ORDER BY id FOR NO KEY UPDATE",
            {"document_type": document_type, "keys": list(keys), "creating": creating},
        )

    def add_values_count(self, id: UUID, delta: int) -> None:
        self.connection.execute(
            "UPDATE custom_field_definition SET values_count = values_count + %(delta)s "
            "WHERE org_id = %(org_id)s AND id = %(id)s",
            self.scoped_params({"id": id, "delta": delta}),
        )


VALUE_ROW = (
    "org_id = %(org_id)s AND document_type = %(document_type)s "
    "AND document_id = %(document_id)s AND line_no = %(line_no)s"
)
PROJECTION_INSERT = (
    "INSERT INTO custom_field_search (org_id, field_id, document_type, document_id, line_no, "
    "value_norm, value_num, value_ccy, value_date) VALUES (%(org_id)s, %(field_id)s, "
    "%(document_type)s, %(document_id)s, %(line_no)s, %(value_norm)s, %(value_num)s, "
    "%(value_ccy)s, %(value_date)s)"
)


class ValueRepository(ScopedRepo[object]):
    """The value rows and their search projection."""

    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def _key(self, document_type: str, document_id: UUID, line_no: int) -> dict[str, object]:
        return self.scoped_params(
            {"document_type": document_type, "document_id": document_id, "line_no": line_no}
        )

    def read(self, document_type: str, document_id: UUID, line_no: int) -> dict[str, JsonValue]:
        row = self.connection.execute(
            f"SELECT fields FROM custom_field_value WHERE {VALUE_ROW}",  # noqa: S608
            self._key(document_type, document_id, line_no),
        ).fetchone()
        return cast(dict[str, JsonValue], row[0]) if row else {}

    def read_many(
        self, document_type: str, ids: Sequence[UUID]
    ) -> dict[UUID, dict[str, JsonValue]]:
        """Header (line 0) values of these documents; one with no row is absent."""
        rows = self.connection.execute(
            "SELECT document_id, fields FROM custom_field_value WHERE org_id = %(org_id)s "
            "AND document_type = %(document_type)s AND line_no = 0 "
            "AND document_id = ANY(%(ids)s)",
            self.scoped_params({"document_type": document_type, "ids": list(ids)}),
        ).fetchall()
        return {cast(UUID, r[0]): cast(dict[str, JsonValue], r[1]) for r in rows}

    def ensure_and_lock(
        self, document_type: str, document_id: UUID, line_no: int
    ) -> dict[str, JsonValue]:
        params = self._key(document_type, document_id, line_no)
        self.connection.execute(
            "INSERT INTO custom_field_value (org_id, document_type, document_id, line_no) "
            "VALUES (%(org_id)s, %(document_type)s, %(document_id)s, %(line_no)s) "
            "ON CONFLICT DO NOTHING",
            params,
        )
        # NO KEY UPDATE: the projection FK takes KEY SHARE, which a searchable back-fill needs.
        row = self.connection.execute(
            f"SELECT fields FROM custom_field_value WHERE {VALUE_ROW} FOR NO KEY UPDATE",  # noqa: S608
            params,
        ).fetchone()
        assert row is not None
        return cast(dict[str, JsonValue], row[0])

    def computed(self, document_type: str, document_id: UUID, line_no: int) -> dict[str, JsonValue]:
        """The rule stamps of a document's values (D-50); `{}` when it has no row."""
        row = self.connection.execute(
            f"SELECT computed FROM custom_field_value WHERE {VALUE_ROW}",  # noqa: S608
            self._key(document_type, document_id, line_no),
        ).fetchone()
        return cast(dict[str, JsonValue], row[0]) if row else {}

    def update(
        self,
        document_type: str,
        document_id: UUID,
        line_no: int,
        fields: Mapping[str, JsonValue],
        computed: Mapping[str, JsonValue] | None = None,
    ) -> None:
        """Store `fields`, and the stamps too when `computed` is given (None keeps them)."""
        self.connection.execute(
            "UPDATE custom_field_value SET fields = %(fields)s"
            + (", computed = %(computed)s" if computed is not None else "")
            + f" WHERE {VALUE_ROW}",  # noqa: S608
            self._key(document_type, document_id, line_no)
            | {"fields": Jsonb(dict(fields)), "computed": Jsonb(dict(computed or {}))},
        )

    def delete_projection(self, field_id: UUID, document_id: UUID, line_no: int) -> None:
        self.connection.execute(
            "DELETE FROM custom_field_search WHERE org_id = %(org_id)s "
            "AND field_id = %(field_id)s AND document_id = %(document_id)s "
            "AND line_no = %(line_no)s",
            self.scoped_params(
                {"field_id": field_id, "document_id": document_id, "line_no": line_no}
            ),
        )

    def insert_projections(self, rows: Sequence[Mapping[str, object]]) -> None:
        with self.connection.cursor() as cursor:
            cursor.executemany(PROJECTION_INSERT, [self.scoped_params(row) for row in rows])

    def delete_field_projection(self, field_id: UUID) -> None:
        self.connection.execute(
            "DELETE FROM custom_field_search WHERE org_id = %(org_id)s AND field_id = %(field_id)s",
            self.scoped_params({"field_id": field_id}),
        )

    def holding(self, document_type: str, key: str) -> list[tuple[UUID, int, JsonValue]]:
        """Every value row of the type holding `key`, for the back-fill."""
        cursor = self.connection.execute(
            "SELECT document_id, line_no, fields -> %(key)s::text FROM custom_field_value "
            "WHERE org_id = %(org_id)s AND document_type = %(document_type)s "
            "AND fields ? %(key)s::text",
            self.scoped_params({"document_type": document_type, "key": key}),
        )
        return cast(list[tuple[UUID, int, JsonValue]], cursor.fetchall())


RULE_FIELDS = (
    "id",
    "target_id",
    "version",
    "expression",
    "operand_ids",
    "created_at",
    "created_by",
)
ACTIVE = (
    "SELECT id, target_id, key, version, expression FROM ("
    " SELECT DISTINCT ON (r.target_id) r.id, r.target_id, d.key, r.version, r.expression,"
    " r.operand_ids FROM custom_field_rule r JOIN custom_field_definition d"
    " ON d.org_id = r.org_id AND d.id = r.target_id WHERE r.org_id = %(org_id)s"
    " AND (%(document_type)s::text IS NULL OR d.document_type = %(document_type)s)"
    " ORDER BY r.target_id, r.version DESC) latest WHERE expression IS NOT NULL"
)


class RuleRepository(ScopedRepo[object]):
    """Immutable rule versions; a target's active one is its highest, unless that is a retire."""

    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def versions(self, target_id: UUID) -> list[dict[str, object]]:
        cursor = self.connection.execute(
            f"SELECT {', '.join(RULE_FIELDS)} FROM custom_field_rule "  # noqa: S608
            "WHERE org_id = %(org_id)s AND target_id = %(target_id)s ORDER BY version",
            self.scoped_params({"target_id": target_id}),
        )
        return [dict(zip(RULE_FIELDS, row, strict=True)) for row in cursor.fetchall()]

    def latest(self, target_id: UUID) -> dict[str, object] | None:
        found = self.versions(target_id)
        return found[-1] if found else None

    def insert(self, row: Mapping[str, object]) -> None:
        names = [name for name in RULE_FIELDS if name in row]
        self.connection.execute(
            f"INSERT INTO custom_field_rule (org_id, {', '.join(names)}) "  # noqa: S608
            f"VALUES (%(org_id)s, {', '.join(f'%({name})s' for name in names)})",
            self.scoped_params(
                {
                    name: Jsonb(value) if name == "expression" and value is not None else value
                    for name, value in row.items()
                }
            ),
        )

    def _active(
        self, document_type: str | None, extra: str, params: Mapping[str, object]
    ) -> list[ActiveRule]:
        cursor = self.connection.execute(
            ACTIVE + extra,
            self.scoped_params({"document_type": document_type, **params}),
        )
        return [ActiveRule(*row) for row in cursor.fetchall()]  # type: ignore[arg-type]

    def active(self, document_type: str) -> list[ActiveRule]:
        return self._active(document_type, " ORDER BY id", {})

    def touching(self, definition_id: UUID) -> list[ActiveRule]:
        """Active rules whose target is `definition_id` or that read it."""
        return self._active(
            None,
            " AND (target_id = %(id)s OR %(id)s = ANY(operand_ids)) ORDER BY id",
            {"id": definition_id},
        )

    def lock_publish(self, document_type: str) -> None:
        """Serialise every publish and retire on one document type until the transaction ends."""
        self.connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%(org_id)s::text || ':cf_rules:' || "
            "%(document_type)s, 0))",
            self.scoped_params({"document_type": document_type}),
        )


def _wire(row: Mapping[str, object]) -> dict[str, object]:
    return {
        name: Jsonb(value)
        if name in ("default_value", "validation") and value is not None
        else value
        for name, value in row.items()
    }


GROUP_FIELDS = (
    "id",
    "name",
    "help_text",
    "selection",
    "document_types",
    "required_on",
    "reportable",
    "sensitive",
    "read_permission",
    "edit_permission",
    "unit_id",
    "created_at",
    "created_by",
    "retired_at",
    "retired_by",
    "version",
)
# Columns a PATCH may change: neither `selection` nor anything from `created_at` on.
GROUP_EDITABLE = tuple(
    name for name in GROUP_FIELDS[1 : GROUP_FIELDS.index("created_at")] if name != "selection"
)
TAG_FIELDS = (
    "id",
    "group_id",
    "name",
    "swatch",
    "created_at",
    "created_by",
    "retired_at",
    "retired_by",
    "version",
)
HELD_FIELDS = (
    "group_id",
    "group_name",
    "tag_id",
    "tag_name",
    "tag_swatch",
    "tag_retired",
    "group_retired",
    "sensitive",
    "read_permission",
)
DOCUMENT_ROW = (
    "org_id = %(org_id)s AND document_type = %(document_type)s AND document_id = %(document_id)s"
)


class LabelRepository(ScopedRepo[object]):
    """Label groups, their tags and the tags documents hold."""

    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def _rows(
        self,
        table: str,
        fields: tuple[str, ...],
        where: str,
        params: Mapping[str, object] | None,
    ) -> list[dict[str, object]]:
        cursor = self.connection.execute(
            f"SELECT {', '.join(fields)} FROM {table} WHERE org_id = %(org_id)s {where}",  # noqa: S608
            self.scoped_params(params),
        )
        return [dict(zip(fields, row, strict=True)) for row in cursor.fetchall()]

    def _insert(self, table: str, fields: tuple[str, ...], row: Mapping[str, object]) -> None:
        names = [name for name in fields if name in row]
        self.connection.execute(
            f"INSERT INTO {table} (org_id, {', '.join(names)}) "  # noqa: S608
            f"VALUES (%(org_id)s, {', '.join(f'%({name})s' for name in names)})",
            self.scoped_params(row),
        )

    def _update(
        self, table: str, columns: tuple[str, ...], id: UUID, row: Mapping[str, object]
    ) -> None:
        sets = ", ".join(f"{name} = %({name})s" for name in (*columns, "retired_at", "retired_by"))
        self.connection.execute(
            f"UPDATE {table} SET {sets}, version = version + 1 "  # noqa: S608
            "WHERE org_id = %(org_id)s AND id = %(id)s",
            self.scoped_params(dict(row) | {"id": id}),
        )

    def groups(
        self, where: str, params: Mapping[str, object] | None = None
    ) -> list[dict[str, object]]:
        return self._rows("label_group", GROUP_FIELDS, where, params)

    def group(self, id: UUID, lock: str | None = None) -> dict[str, object] | None:
        found = self.groups("AND id = %(id)s" + (f" FOR {lock}" if lock else ""), {"id": id})
        return found[0] if found else None

    def insert_group(self, row: Mapping[str, object]) -> None:
        self._insert("label_group", GROUP_FIELDS, row)

    def update_group(self, id: UUID, row: Mapping[str, object]) -> None:
        self._update("label_group", GROUP_EDITABLE, id, row)

    def tags(
        self, where: str, params: Mapping[str, object] | None = None
    ) -> list[dict[str, object]]:
        return self._rows("label_tag", TAG_FIELDS, where, params)

    def tag(self, id: UUID, lock: str | None = None) -> dict[str, object] | None:
        found = self.tags("AND id = %(id)s" + (f" FOR {lock}" if lock else ""), {"id": id})
        return found[0] if found else None

    def insert_tag(self, row: Mapping[str, object]) -> None:
        self._insert("label_tag", TAG_FIELDS, row)

    def update_tag(self, id: UUID, row: Mapping[str, object]) -> None:
        self._update("label_tag", ("name", "swatch"), id, row)

    def lock_document(self, document_type: str, document_id: UUID) -> None:
        """Serialise every tag write on one document until the transaction ends."""
        self.connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%(org_id)s::text || ':tags:' || "
            "%(document_type)s || ':' || %(document_id)s::text, 0))",
            self.scoped_params({"document_type": document_type, "document_id": document_id}),
        )

    def held(self, document_type: str, document_id: UUID) -> list[dict[str, object]]:
        """Every tag on the document with its group's names and restrictions, in display order."""
        cursor = self.connection.execute(
            "SELECT g.id, g.name, t.id, t.name, t.swatch, t.retired_at IS NOT NULL, "
            "g.retired_at IS NOT NULL, g.sensitive, g.read_permission "
            "FROM document_tag d "
            "JOIN label_tag t ON t.org_id = d.org_id AND t.id = d.tag_id "
            "JOIN label_group g ON g.org_id = d.org_id AND g.id = d.group_id "
            "WHERE d.org_id = %(org_id)s AND d.document_type = %(document_type)s "
            "AND d.document_id = %(document_id)s ORDER BY lower(g.name), lower(t.name)",
            self.scoped_params({"document_type": document_type, "document_id": document_id}),
        )
        return [dict(zip(HELD_FIELDS, row, strict=True)) for row in cursor.fetchall()]

    def held_many(
        self, document_type: str, document_ids: Sequence[UUID]
    ) -> dict[UUID, list[dict[str, object]]]:
        """`held` for many documents in one query; a document holding nothing is absent."""
        if not document_ids:
            return {}
        cursor = self.connection.execute(
            "SELECT d.document_id, g.id, g.name, t.id, t.name, t.swatch, t.retired_at IS NOT NULL, "
            "g.retired_at IS NOT NULL, g.sensitive, g.read_permission "
            "FROM document_tag d "
            "JOIN label_tag t ON t.org_id = d.org_id AND t.id = d.tag_id "
            "JOIN label_group g ON g.org_id = d.org_id AND g.id = d.group_id "
            "WHERE d.org_id = %(org_id)s AND d.document_type = %(document_type)s "
            "AND d.document_id = ANY(%(document_ids)s) ORDER BY lower(g.name), lower(t.name)",
            self.scoped_params(
                {"document_type": document_type, "document_ids": list(document_ids)}
            ),
        )
        held: dict[UUID, list[dict[str, object]]] = {}
        for document_id, *row in cursor.fetchall():
            held.setdefault(cast(UUID, document_id), []).append(
                dict(zip(HELD_FIELDS, row, strict=True))
            )
        return held

    def add_tags(self, rows: Sequence[Mapping[str, object]]) -> None:
        with self.connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO document_tag (org_id, document_type, document_id, group_id, tag_id) "
                "VALUES (%(org_id)s, %(document_type)s, %(document_id)s, %(group_id)s, %(tag_id)s)",
                [self.scoped_params(row) for row in rows],
            )

    def remove_tags(self, document_type: str, document_id: UUID, tag_ids: Sequence[UUID]) -> None:
        self.connection.execute(
            f"DELETE FROM document_tag WHERE {DOCUMENT_ROW} AND tag_id = ANY(%(tag_ids)s)",  # noqa: S608
            self.scoped_params(
                {
                    "document_type": document_type,
                    "document_id": document_id,
                    "tag_ids": list(tag_ids),
                }
            ),
        )
