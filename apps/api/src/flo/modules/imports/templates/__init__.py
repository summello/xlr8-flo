"""Code-owned, versioned templates; an organization's custom fields join the mapping targets."""

from typing import Final

import psycopg

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.service import import_fields
from flo.modules.imports.schemas import Column, Template

CUSTOM_PREFIX: Final = "custom_fields."
CUSTOM_FIELD_DOCUMENTS: Final = {"projects": "project"}

REGISTRY: dict[str, Template] = {}


def register(template: Template) -> None:
    if template.name in REGISTRY:
        raise ValueError("template already registered")
    names = [column.name for column in template.columns]
    if len(names) != len(set(names)) or not set(template.key_columns) <= set(names):
        raise ValueError("invalid template columns")
    REGISTRY[template.name] = template


def get_template(name: str) -> Template:
    template = REGISTRY.get(name)
    if template is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    return template


def approved_custom_fields(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, template_name: str
) -> tuple[Column, ...]:
    """The importable custom fields of the template's document type as optional columns."""
    document = CUSTOM_FIELD_DOCUMENTS.get(template_name)
    if document is None:
        return ()
    return tuple(
        Column(
            name=CUSTOM_PREFIX + found.definition.key,
            type="decimal"
            if found.definition.field_type in ("number", "money")
            else "date"
            if found.definition.field_type == "date"
            else "text",
        )
        for found in import_fields(connection, scope, document)
        if found.refused is None
    )
