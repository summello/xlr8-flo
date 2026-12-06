from __future__ import annotations

import asyncio
from collections.abc import Iterator
from uuid import UUID, uuid4

import httpx
import pytest

from flo.api.customfields import router
from flo.api.labels import router as labels_router
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import FieldDefinitionCreate
from flo.modules.customfields.service import CustomFieldService
from flo.modules.identity.models import AuthorizationTarget
from tests.authz.conftest import ROOT, AuthorizationDatabase, load_migration
from tests.authz.conftest import authorization_database as authorization_database
from tests.authz.test_effective_access import grant_permissions
from tests.authz.test_resolver import insert_identity, service_for
from tests.org.conftest import app_for as org_app_for
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database


@pytest.fixture
def cf_db(org_database: AuthorizationDatabase) -> Iterator[AuthorizationDatabase]:
    master = load_migration(ROOT / "migrations/20260826_0015_master_records.py", "cf_master")
    migration = load_migration(
        ROOT / "migrations/20261108_0093_custom_field_definitions.py", "cf_definitions"
    )
    values = load_migration(ROOT / "migrations/20261202_0098_custom_field_search.py", "cf_search")
    sensitive = load_migration(
        ROOT / "migrations/20261203_0114_custom_field_sensitive.py", "cf_sensitive"
    )
    propagation = load_migration(
        ROOT / "migrations/20261203_0115_custom_field_propagation.py", "cf_propagation"
    )
    rules = load_migration(ROOT / "migrations/20261203_0125_custom_field_rules.py", "cf_rules")
    master.upgrade(org_database.connection)
    migration.upgrade(org_database.connection)
    values.upgrade(org_database.connection)
    sensitive.upgrade(org_database.connection)
    propagation.upgrade(org_database.connection)
    rules.upgrade(org_database.connection)
    try:
        yield org_database
    finally:
        rules.downgrade(org_database.connection)
        propagation.downgrade(org_database.connection)
        sensitive.downgrade(org_database.connection)
        values.downgrade(org_database.connection)
        migration.downgrade(org_database.connection)
        master.downgrade(org_database.connection)


def body(**changes: object) -> dict[str, object]:
    return {
        "document_type": "project",
        "key": "cost_centre",
        "field_type": "text",
        "label": "Cost centre",
        "help_text": "Where the work is charged.",
        "effective_from": "2026-01-01",
    } | changes


def call(db, viewer, method, path="", json=None, headers=None):
    app = org_app_for(db, viewer)
    app.include_router(router)

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as client:
            return await client.request(
                method, "/api/v1/custom-fields" + path, json=json, headers=headers
            )

    return asyncio.run(send())


def admin(db) -> UUID:
    grant_permissions(db, db.actor_id, "master.manage", "master.read")
    return db.actor_id


def reader(db, target=None, label="reader") -> UUID:
    """A user holding only `master.read`, at the organization unless `target` says otherwise."""
    user = insert_identity(db, label)
    with service_for(db, Scope(db.org_a), "grant-reader") as identity:
        role = identity.create_role(f"role-{uuid4().hex[:8]}", "Reader")
        identity.grant_permission(role.id, "master.read")
        identity.grant_role(user, role.id, target or AuthorizationTarget.organization(db.org_a))
    return user


def make(db, org: UUID | None = None, **changes: object):
    return CustomFieldService(db.connection, Scope(org or db.org_a), db.actor_id).create(
        FieldDefinitionCreate.model_validate(body(**changes))
    )


def version(response) -> dict[str, str]:
    return {"If-Match": response.headers["ETag"]}


@pytest.fixture
def labels_db(cf_db: AuthorizationDatabase) -> Iterator[AuthorizationDatabase]:
    migration = load_migration(ROOT / "migrations/20261203_0121_label_groups.py", "cf_labels")
    migration.upgrade(cf_db.connection)
    swatch = load_migration(ROOT / "migrations/20261203_0123_tag_swatch.py", "cf_tag_swatch")
    swatch.upgrade(cf_db.connection)
    try:
        yield cf_db
    finally:
        swatch.downgrade(cf_db.connection)
        migration.downgrade(cf_db.connection)


def lcall(db, viewer, method, path="", json=None, headers=None):
    app = org_app_for(db, viewer)
    app.include_router(labels_router)

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as client:
            return await client.request(
                method, "/api/v1/label-groups" + path, json=json, headers=headers
            )

    return asyncio.run(send())
