"""The search projection of custom field values, and the search over it (CUS-009, D-12).

`custom_field_value` is the source of truth; `custom_field_search` can be rebuilt from it.
Text is normalised here only, never in SQL, so writes and operands cannot drift apart.
"""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import NamedTuple, cast
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import JsonValue

from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.models import DefinitionRepository, ValueRepository
from flo.modules.customfields.schemas import (
    DOCUMENT_TYPES,
    DocumentKey,
    FieldDefinitionRead,
    FieldFilter,
)
from flo.modules.customfields.validation import DATETIME, DECIMAL, bad, parse_datetime
from flo.modules.org.service import validate_currency

TEXT_LIMIT = 600  # longer text is "long text": not searchable, and bounds a btree entry
UNSTORABLE = re.compile("[\\x00\\ud800-\\udfff]")  # Postgres text and jsonb refuse these
COLUMN = {
    "number": "value_num",
    "money": "value_num",
    "datetime": "value_num",
    "date": "value_date",
}
RANGED = ("number", "money", "date", "datetime")
TEXTUAL = ("text", "single_select")
SQL_OPERATOR = {"eq": sql.SQL("="), "gte": sql.SQL(">="), "lte": sql.SQL("<=")}


class Projected(NamedTuple):
    value_norm: str | None = None
    value_num: Decimal | None = None
    value_ccy: str | None = None  # set for money only
    value_date: date | None = None


def is_projected(field_type: object, searchable: object) -> bool:
    return bool(searchable) and field_type != "multi_select"  # lists are searched through GIN


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()[:TEXT_LIMIT]


def projected(field_type: str, value: JsonValue) -> Projected:
    """The search columns for a stored, already-validated value."""
    if field_type == "boolean":
        return Projected(value_norm="true" if value else "false")
    if field_type == "money":
        money = cast(dict[str, str], value)
        # The value's own currency travels with the amount: it is never reinterpreted.
        return Projected(value_num=Decimal(money["amount"]), value_ccy=money["currency"])
    text = cast(str, value)
    if field_type == "number":
        return Projected(value_num=Decimal(text))
    if field_type == "date":
        return Projected(value_date=date.fromisoformat(text))
    if field_type == "datetime":  # microseconds since the epoch, in integers
        since = parse_datetime(text) - datetime(1970, 1, 1, tzinfo=UTC)
        micros = (since.days * 86400 + since.seconds) * 1_000_000 + since.microseconds
        return Projected(value_num=Decimal(micros))
    if field_type == "reference":
        return Projected(value_norm=str(UUID(text)))
    return Projected(value_norm=_norm(text))


def check_searchable(row: Mapping[str, object]) -> None:
    """422 when the merged definition is searchable but may not be."""
    if not row["searchable"]:
        return
    if row["sensitive"] or row["read_permission"] is not None:  # a filter would be a value oracle
        raise bad(
            "searchable",
            "A sensitive or permission-restricted field cannot be searchable. Turn searchable off "
            "in the same change.",
            "searchable_restricted",
        )
    rule = cast(Mapping[str, object], row["validation"])
    if row["field_type"] == "text" and cast(int, rule.get("max_length", 200)) > TEXT_LIMIT:
        raise bad(
            "searchable",
            f"Text longer than {TEXT_LIMIT} characters cannot be searchable.",
            "searchable_text_too_long",
        )
    if row["field_type"] == "money" and "currency" not in rule:
        raise bad(
            "searchable",
            "A searchable money field needs a fixed currency in validation.currency.",
            "searchable_money_needs_currency",
        )


def sync_projection(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    definition: FieldDefinitionRead,
    was_projected: bool,
) -> None:
    """Back-fill when `definition` became projected; delete its rows when it stopped."""
    now = is_projected(definition.field_type, definition.searchable)
    if now == was_projected:
        return
    repo = ValueRepository(connection, scope)
    if not now:
        repo.delete_field_projection(definition.id)
        return
    # ponytail: back-fill reads one org's values for one field into memory in the flip
    # transaction; batch it by document_id when one field exceeds ~50k values.
    repo.insert_projections(
        [
            {
                "field_id": definition.id,
                "document_type": definition.document_type,
                "document_id": document_id,
                "line_no": line_no,
                **projected(definition.field_type, value)._asdict(),
            }
            for document_id, line_no, value in repo.holding(
                definition.document_type, definition.key
            )
        ]
    )


def _invalid(key: str, message: str) -> ProblemError:
    return bad(f"filters.{key}", message, "invalid_filter")


def _operand(field_type: str, key: str, value: JsonValue) -> Projected:
    """Parse by type, not by the definition's rules: a retired option stays searchable."""
    error = _invalid(key, f"{key}: not a valid {field_type} search operand.")
    if field_type == "boolean":
        if not isinstance(value, bool):
            raise error
        return projected(field_type, value)
    if field_type == "money":
        if not isinstance(value, dict) or value.keys() != {"amount", "currency"}:
            raise error
        amount, currency = value["amount"], value["currency"]
        if not isinstance(amount, str) or not DECIMAL.fullmatch(amount):
            raise error
        try:
            validate_currency(currency if isinstance(currency, str) else "", key)
        except ProblemError:
            raise error from None
        return projected(field_type, value)
    if not isinstance(value, str) or UNSTORABLE.search(value):
        raise error
    shape = {"number": DECIMAL, "datetime": DATETIME}.get(field_type)
    if shape is not None and not shape.fullmatch(value):
        raise error
    if field_type == "date" and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise error
    try:
        return projected(field_type, value)
    except (ValueError, TypeError):  # not a real date or id; a datetime without an offset
        raise error from None


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _predicates(field_type: str, wanted: FieldFilter) -> tuple[list[sql.Composable], list[object]]:
    key = wanted.key
    given = {
        name: value
        for name in ("eq", "gte", "lte", "prefix", "contains")
        if (value := getattr(wanted, name)) is not None
    }
    if not given or (len(given) > 1 and given.keys() != {"gte", "lte"}):
        raise _invalid(key, f"{key}: give eq, prefix, contains, or gte and/or lte.")
    clauses: list[sql.Composable] = []
    params: list[object] = []
    for name, value in given.items():
        if name in ("prefix", "contains"):
            if field_type not in TEXTUAL:
                raise _invalid(key, f"{key}: {name} is for text and single_select only.")
            norm = cast(str, _operand(field_type, key, value).value_norm)
            if len(norm) < (3 if name == "contains" else 1):
                raise _invalid(key, f"{key}: {name} is too short.")
            clauses.append(sql.SQL("s.value_norm LIKE %s ESCAPE '\\'"))
            params.append(("%" if name == "contains" else "") + _like(norm) + "%")
            continue
        if name != "eq" and field_type not in RANGED:
            raise _invalid(key, f"{key}: {name} is not supported for {field_type}.")
        operand = _operand(field_type, key, value)
        column = COLUMN.get(field_type, "value_norm")
        if field_type == "money":
            clauses.append(sql.SQL("s.value_ccy = %s"))
            params.append(operand.value_ccy)
        clauses.append(sql.SQL("s.{} {} %s").format(sql.Identifier(column), SQL_OPERATOR[name]))
        params.append(getattr(operand, column))
    return clauses, params


def search_query(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    filters: Sequence[FieldFilter],
) -> tuple[sql.Composed, list[object]]:
    """The statement `find_documents` runs; call inside a tenant transaction."""
    if document_type not in DOCUMENT_TYPES:
        raise ValueError(f"unknown document type {document_type}")
    if not filters:
        raise bad("filters", "Give at least one filter.", "invalid_filter")
    repo = DefinitionRepository(connection, scope)
    where: list[sql.Composable] = [sql.SQL("v.org_id = %s AND v.document_type = %s")]
    params: list[object] = [scope.org_id, document_type]
    for wanted in filters:
        found = (
            repo.rows(  # retired included: history stays searchable (CUS-010)
                "AND document_type = %(document_type)s AND key = %(key)s",
                {"document_type": document_type, "key": wanted.key},
            )
            if not UNSTORABLE.search(wanted.key)
            else []
        )
        if not found or not found[0]["searchable"]:
            raise bad(
                f"filters.{wanted.key}",
                f"{wanted.key} is not a searchable field.",
                "not_searchable",
            )
        field_type = cast(str, found[0]["field_type"])
        if field_type == "multi_select":
            only_eq = wanted.model_dump(exclude_none=True).keys() == {"key", "eq"}
            if not only_eq or not isinstance(wanted.eq, str) or UNSTORABLE.search(wanted.eq):
                raise _invalid(wanted.key, f"{wanted.key}: give eq with one option code.")
            where.append(sql.SQL("v.fields @> %s::jsonb"))
            params.append(Jsonb({wanted.key: [wanted.eq]}))
            continue
        clauses, operands = _predicates(field_type, wanted)
        where.append(
            sql.SQL(
                "EXISTS (SELECT 1 FROM custom_field_search s WHERE s.org_id = v.org_id "
                "AND s.field_id = %s AND s.document_id = v.document_id "
                "AND s.line_no = v.line_no AND {})"
            ).format(sql.SQL(" AND ").join(clauses))
        )
        params.extend([found[0]["id"], *operands])
    # ponytail: the matching id list is passed whole to the grid query, the same ceiling as
    # granted_params' project array (~5k projects in one org); return a composable clause if a
    # filter matches more.
    statement = sql.SQL(
        "SELECT v.document_id, v.line_no FROM custom_field_value v WHERE {} "
        "ORDER BY v.document_id, v.line_no"
    ).format(sql.SQL(" AND ").join(where))
    return statement, params


def find_documents(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    filters: Sequence[FieldFilter],
) -> list[DocumentKey]:
    """Keys of this organisation's documents matching every filter. Returns keys, never
    documents: the caller intersects them with its own authorized query."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        statement, params = search_query(connection, scope, document_type, filters)
        rows = connection.execute(statement, params).fetchall()
    return [DocumentKey(cast(UUID, row[0]), cast(int, row[1])) for row in rows]
