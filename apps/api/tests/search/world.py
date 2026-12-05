"""Records of every searchable type in several units, over the purchasing lifecycle chain."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from flo.kernel.tenancy.context import Scope
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from tests.isolation.test_real_sessions import login
from tests.org.test_bootstrap import settings
from tests.purchasing.test_purchase_orders import create, ready
from tests.requisitions.test_header import draft, org_svc, project, unit
from tests.requisitions.test_lifecycle import sql

TYPES = ["project", "requisition", "rfq", "purchase_order", "vendor"]
TRADING, LEGAL = "Zephyr Supplies", "Quillon Holdings"
SUBJECT = "subject@example.test"


@pytest.fixture(name="world")
def search_world(lifecycle_db):
    db, _ = lifecycle_db
    rfq, row, vendor_id, _, award_id, unit_id = ready(db)
    sql(
        db,
        "UPDATE vendor SET trading_name=%s, legal_name=%s WHERE id=%s RETURNING number",
        (TRADING, LEGAL, vendor_id),
    )
    po = create(db, rfq, vendor_id, award_id, "4")
    projects = ProjectService(db[0], Scope(db[1]), db[3], settings(db[0]))
    bu_a = SimpleNamespace(id=unit_id)
    pa = projects.get(row.project_id)
    sa = projects.create(
        ProjectCreate(
            bu_id=unit_id,
            parent_id=pa.id,
            name="Subsidiary works",
            department_code="D",
            ledger_account_code="L",
        )
    )
    sra = draft(db, bu_a)
    ou = org_svc(db).create_unit(OrgUnitCreate(code="A1", name="A1", kind="ou", parent_id=unit_id))
    pa1 = project(db, ou)
    ra1 = draft(db, p=pa1)
    bu_b = unit(db, "BUB")
    pb = project(db, bu_b)
    rb = draft(db, p=pb)
    foreign_project = project(db, org=db[2])
    foreign_requisition = draft(db, p=foreign_project, org=db[2])
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = {str(code): role for code, role in identity.seed_baseline_roles().items()}
    return SimpleNamespace(
        db=db,
        identity=identity,
        roles=roles,
        bu_a=unit_id,
        bu_b=bu_b.id,
        ou=ou.id,
        PA=pa,
        SA=sa,
        PA1=pa1,
        PB=pb,
        RA=row,
        SRA=sra,
        RA1=ra1,
        RB=rb,
        QA=rfq,
        POA=po,
        V=projects.connection.execute(
            "SELECT id, number FROM vendor WHERE id=%s", (vendor_id,)
        ).fetchone(),
        foreign_project=foreign_project,
        foreign_requisition=foreign_requisition,
    )


def organization(w):
    return AuthorizationTarget.organization(w.db[1])


def bu(id):
    return AuthorizationTarget(ScopeType.BU, id)


def on_project(id):
    return AuthorizationTarget(ScopeType.PROJECT, id)


def new_user(w, email=SUBJECT):
    """A second member of org A with the bootstrap administrator's password."""
    user = uuid4()
    w.db[0].execute(
        "INSERT INTO identity (id, email, password_hash) "
        "SELECT %s, %s, password_hash FROM identity WHERE id=%s",
        (user, email, w.db[3]),
    )
    w.db[0].execute(
        "INSERT INTO identity_membership (identity_id, org_id) VALUES (%s, %s)", (user, w.db[1])
    )
    return user


def regrant(w, user, role, target):
    """Replace every grant of `user` with one baseline role at `target`."""
    sql(w.db, "DELETE FROM user_role WHERE user_id=%s RETURNING 1", (user,))
    return w.identity.grant_role(user, w.roles[role].id, target)


async def signed_in(w, browser):
    """A signed-in, MFA-verified second user; regrant it per case."""
    user = new_user(w)
    regrant(w, user, "organization-administrator", organization(w))
    await login(browser, SUBJECT)
    return user


async def find(browser, q, **params):
    response = await browser.get("/api/v1/search", params={"q": q, **params})
    assert response.status_code == 200, response.text
    return {g["type"]: g for g in response.json()["groups"]}


def ids(groups, type_):
    return [hit["id"] for hit in groups[type_]["hits"]]
