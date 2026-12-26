from collections.abc import Iterator
from datetime import date

import pytest
from psycopg.conninfo import make_conninfo

from flo.api.auth import get_auth_settings
from flo.api.projects import router
from flo.kernel.config import Settings
from flo.kernel.tenancy.context import Scope
from flo.modules.identity.models import AuthorizationTarget
from flo.modules.org.schemas import MasterCreate, OrgUnitCreate
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from tests.authz.conftest import ROOT, load_migration
from tests.authz.conftest import authorization_database as authorization_database
from tests.authz.test_effective_access import build_app, grant_permissions
from tests.authz.test_resolver import service_for
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database


@pytest.fixture
def project_db(org_database) -> Iterator:
    db = org_database
    migrations = [
        load_migration(ROOT / ("migrations/" + name), name)
        for name in [
            next((ROOT / "migrations").glob("*_approval_contributor.py")).name,
            "20260826_0015_master_records.py",
            "20260826_0017_projects.py",
            "20260826_0018_project_hierarchy.py",
            "20260826_0019_ledger.py",
            "20260826_0020_project_balance.py",
            "20260826_0022_reservation_release.py",
            "20260826_0023_ledger_lineage.py",
            "20261008_0025_project_lifecycle.py",
            "20261009_0032_project_schedule.py",
            "20261008_0027_import_batch.py",
            "20261009_0034_import_rows.py",
            "20261009_0036_project_external_ref.py",
            "20261009_0039_requisitions.py",
            "20261009_0037_workflow_definitions.py",
            "20261009_0043_approval_instances.py",
            "20261009_0044_approval_decisions.py",
            "20261009_0045_approval_material.py",
            "20261009_0048_requisition_lifecycle.py",
            "20261009_0050_budget_change_requests.py",
            "20261009_0051_project_event_system_actor.py",
            "20261014_0054_project_requests.py",
            "20261014_0055_budget_change_allocation_kind.py",
            "20261015_0063_project_requested_budget.py",
            # RequisitionService.create reads custom field definitions (E16-S04).
            "20261108_0093_custom_field_definitions.py",
            "20261202_0098_custom_field_search.py",
            "20261203_0114_custom_field_sensitive.py",
            "20261203_0115_custom_field_propagation.py",
            "20261203_0125_custom_field_rules.py",
        ]
    ]
    with db.connection.transaction():
        for migration in migrations:
            migration.upgrade(db.connection)
        # E22-S07 columns only; migration 0066 itself needs tables this fixture never builds.
        db.connection.execute(
            "ALTER TABLE identity ADD COLUMN IF NOT EXISTS display_name text, "
            "ADD COLUMN IF NOT EXISTS row_version integer NOT NULL DEFAULT 1"
        )
    try:
        for org in (db.org_a, db.org_b):
            svc = OrgService(db.connection, Scope(org), db.actor_id)
            # D-22: new projects are base-currency; set directly so no audit row is added.
            db.connection.execute("UPDATE organization SET base_currency='USD' WHERE id=%s", (org,))
            svc.create_master(
                "department",
                MasterCreate(code="D", name="Department", effective_from=date(2000, 1, 1)),
            )
            svc.create_master(
                "ledger_account",
                MasterCreate(
                    code="L",
                    name="Ledger",
                    effective_from=date(2000, 1, 1),
                    attributes={"account_type": "expense"},
                ),
            )
        grant_permissions(db, db.actor_id, "project.create", "project.read", "project.update")
        with service_for(db, Scope(db.org_b), "foreign-creator") as identity:
            role = identity.create_role("foreign-creator", "Foreign creator")
            identity.grant_role(db.actor_id, role.id, AuthorizationTarget.organization(db.org_b))
        yield db
    finally:
        # The 0055 downgrade refuses while allocation requests exist; tests make them.
        db.connection.execute("DELETE FROM budget_change_request WHERE kind='allocation'")
        for migration in reversed(migrations):
            migration.downgrade(db.connection)


def settings(db):
    return Settings(
        database_url=make_conninfo(db.connection.info.dsn, password=db.connection.info.password)
    )


def service(db, org=None, connection=None):
    return ProjectService(
        connection or db.connection, Scope(org or db.org_a), db.actor_id, settings(db)
    )


def unit(db, code="BU", org=None):
    return OrgService(db.connection, Scope(org or db.org_a), db.actor_id).create_unit(
        OrgUnitCreate(code=code, name=code, kind="bu")
    )


def body(bu, **changes):
    return ProjectCreate(
        bu_id=bu.id,
        name="Project",
        department_code="D",
        ledger_account_code="L",
        currency="USD",
        **changes,
    )


def app_for(db, viewer=None):
    app = build_app(db, viewer or db.actor_id)
    app.include_router(router)
    app.dependency_overrides[get_auth_settings] = lambda: settings(db)
    return app
