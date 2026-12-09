"""A fully migrated database with two organizations, for the value and search tests (E16-S02)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import (
    DocumentKey,
    FieldDefinitionCreate,
    FieldDefinitionPatch,
    FieldDefinitionRead,
    FieldFilter,
)
from flo.modules.customfields.service import (
    CustomFieldService,
    find_documents,
    get_values,
    set_values,
)
from tests.org.test_bootstrap import admin_id, create

ON = date(2026, 6, 1)


@dataclass
class Db:
    url: str
    connection: psycopg.Connection[tuple[object, ...]]
    org: UUID
    org_b: UUID
    actor: UUID
    actor_b: UUID

    def scope(self, org: UUID | None = None) -> Scope:
        return Scope(org or self.org)

    def service(self, org: UUID | None = None, connection=None) -> CustomFieldService:
        actor = self.actor_b if org == self.org_b else self.actor
        return CustomFieldService(connection or self.connection, self.scope(org), actor)

    def define(self, key, field_type="text", org=None, **changes) -> FieldDefinitionRead:
        return self.service(org).create(
            FieldDefinitionCreate.model_validate(
                {
                    "document_type": "project",
                    "key": key,
                    "field_type": field_type,
                    "label": key,
                    "help_text": "Help.",
                    "effective_from": "2026-01-01",
                }
                | changes
            )
        )

    def patch(self, id: UUID, connection=None, **changes) -> FieldDefinitionRead:
        service = self.service(connection=connection)
        version = service.get(id).version
        return service.update(id, FieldDefinitionPatch.model_validate(changes), f'"{version}"')

    def retire(self, id: UUID) -> None:
        self.service().retire(id, f'"{self.service().get(id).version}"')

    def set(
        self,
        document_id: UUID,
        values,
        document_type="project",
        line_no=0,
        org=None,
        connection=None,
        **changes,
    ):
        arguments = {
            "unit_id": None,
            "on": ON,
            "document_currency": "USD",
            "creating": False,
            "frozen": False,
            "permits": None,
        } | changes
        return set_values(
            connection or self.connection,
            self.scope(org),
            AuditActor(ActorKind.USER, self.actor_b if org == self.org_b else self.actor),
            document_type,
            DocumentKey(document_id, line_no),
            values=values,
            **arguments,
        )

    def get(self, document_id, document_type="project", line_no=0, org=None):
        return get_values(
            self.connection, self.scope(org), document_type, DocumentKey(document_id, line_no)
        )

    def find(self, *filters, document_type="project", org=None) -> set[UUID]:
        found = find_documents(
            self.connection,
            self.scope(org),
            document_type,
            [FieldFilter.model_validate(f) for f in filters],
        )
        return {key.document_id for key in found}

    def rows(self, query: str, params=(), org=None) -> list[tuple[object, ...]]:
        with tenant_transaction(self.connection, self.scope(org)):
            return self.connection.execute(query, params).fetchall()

    def count(self, id: UUID) -> int:
        return self.service().get(id).values_count


@pytest.fixture
def db(migrated_database: str) -> Iterator[Db]:
    with (
        psycopg.connect(migrated_database, autocommit=True) as connection,
        correlation_context("custom-field-values"),
    ):
        first = create(connection)
        second = create(connection, "SECOND", "second@example.test")
        yield Db(
            migrated_database,
            connection,
            first.org_id,
            second.org_id,
            admin_id(connection),
            admin_id(connection, "second@example.test"),
        )


@contextmanager
def other(db: Db) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(db.url, autocommit=True) as connection:
        connection.execute("SET lock_timeout = '12s'")
        yield connection


class Worker(threading.Thread):
    """Runs `work(connection)` on its own connection and keeps its result or error."""

    def __init__(self, db: Db, work: Callable) -> None:
        super().__init__(daemon=True)
        self.db, self.work = db, work
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            with other(self.db) as connection, correlation_context("custom-field-worker"):
                self.work(connection)
        except BaseException as error:  # noqa: BLE001 - re-raised by finish()
            self.error = error

    def finish(self) -> None:
        self.join(15)
        assert not self.is_alive(), "worker did not finish"
        if self.error:
            raise self.error
